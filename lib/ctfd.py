#!/usr/bin/env python3
"""
ctfd — generic CTFd-platform client for sapper (cookie auth).

Implements the same duck-typed interface as lib/arena.py's ArenaClient so
`cmd_bench` / `cmd_flag` / `cmd_arena` work unchanged:

    list_challenges()  -> [{unique_code, description, is_completed, ...}]
    start_challenge(code) -> {"container_addr": [...]}
    submit_flag(code, flag) -> {"correct": bool, "awarded": int, ...}
    close_challenge(code) -> dict
    get_hint(code) -> {}

Auth: session cookie via env CTF_COOKIE (e.g. "session=..."). CTFd API POSTs
require the CSRF-Token header — the nonce is scraped from the /challenges
page (`'csrfNonce': "..."` inside window.init) and refreshed on failure.

Endpoints are overridable because plugins differ between deployments:

    env: CTF_BASE_URL          e.g. https://ctf.show
         CTF_COOKIE            full Cookie header string
         CTF_PATH_LIST         default /api/v1/challenges
         CTF_PATH_DETAIL       default /api/v1/challenges/{id}
         CTF_PATH_ATTEMPT      default /api/v1/challenges/attempt
         CTF_PATH_INSTANCE     default /api/v1/plugins/ctfd-whale/container
                               (GET status / POST boot / DELETE destroy)
         CTF_PATH_NONCE_PAGE   default /challenges
         CTF_DYNAMIC_TYPES     default "dynamic_docker" (comma-separated
                               challenge types that need an instance boot)
         CTF_INSTANCE_WAIT_S   default 30 (max seconds to wait for the
                               instance address after boot)

Standard library only (urllib) — no httpx, no SDK install.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_TIMEOUT = 30
DEFAULT_LIST_PATH = "/api/v1/challenges"
DEFAULT_DETAIL_PATH = "/api/v1/challenges/{id}"
DEFAULT_ATTEMPT_PATH = "/api/v1/challenges/attempt"
DEFAULT_INSTANCE_PATH = "/api/v1/plugins/ctfd-whale/container"
DEFAULT_NONCE_PAGE = "/challenges"
DEFAULT_DYNAMIC_TYPES = ("dynamic_docker",)
DEFAULT_INSTANCE_WAIT = 30

_NONCE_RE = re.compile(r"""csrfNonce['"]?\s*:\s*"([0-9a-fA-F]{32,128})\"""")
_ADDR_RES = (
    re.compile(r"https?://[^\s\"'<>]+"),
    re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}\b"),
    re.compile(r"\b(?=[\w-]*\.)[\w-]+(?:\.[\w-]+)+:\d{2,5}\b"),
)
# "nc host port" / "host port" (whitespace-separated, common in CTFd hints)
_HOST_PORT_RE = re.compile(
    r"\b((?:\d{1,3}\.){3}\d{1,3}|[\w-]+(?:\.[\w-]+)+)\s+(\d{2,5})\b")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
# enrich the list with per-challenge details (description) only below this size;
# a 2000+-challenge platform would otherwise take minutes per board refresh
DETAIL_ENRICH_LIMIT = 100


class ArenaError(Exception):
    """User-facing platform failure (bad config, HTTP error, bad payload)."""

    def __init__(self, message: str, *, code: str | None = None,
                 status: int | None = None, detail: dict | None = None):
        self.code = code
        self.status = status
        self.detail = detail or {}
        super().__init__(message)


class CTFdClient:
    """Synchronous CTFd API client (stdlib only, cookie auth)."""

    def __init__(self, base_url: str, cookie: str, timeout: int = DEFAULT_TIMEOUT,
                 paths: dict | None = None, dynamic_types: tuple[str, ...] = DEFAULT_DYNAMIC_TYPES,
                 instance_wait: int = 30):
        if not base_url or not base_url.strip():
            raise ArenaError("CTFd base_url is empty (set CTF_BASE_URL)")
        if not cookie or not cookie.strip():
            raise ArenaError("CTFd cookie is empty (set CTF_COOKIE)")
        self.base_url = base_url.rstrip("/")
        self.cookie = cookie.strip()
        self.timeout = timeout
        paths = paths or {}
        self.path_list = paths.get("list", DEFAULT_LIST_PATH)
        self.path_detail = paths.get("detail", DEFAULT_DETAIL_PATH)
        self.path_attempt = paths.get("attempt", DEFAULT_ATTEMPT_PATH)
        self.path_instance = paths.get("instance", DEFAULT_INSTANCE_PATH)
        self.path_nonce_page = paths.get("nonce_page", DEFAULT_NONCE_PAGE)
        self.dynamic_types = tuple(dynamic_types)
        self.instance_wait = max(0, int(instance_wait))
        self._nonce: str | None = None

    # -- construction ------------------------------------------------------
    @classmethod
    def load(cls, store_root: Path | None = None) -> "CTFdClient":
        """Resolve config: env vars first, then optional arena.json overrides.

        env:  CTF_BASE_URL, CTF_COOKIE, CTF_PATH_* overrides
        file: .sapper/arena.json -> {"platform": "ctfd", "base_url": ...,
              "cookie": "ENV:VAR" | "literal", "paths": {...}, "timeout": N}
        """
        base_url = os.environ.get("CTF_BASE_URL") or ""
        cookie = os.environ.get("CTF_COOKIE") or ""
        timeout = DEFAULT_TIMEOUT
        paths = {
            "list": os.environ.get("CTF_PATH_LIST") or DEFAULT_LIST_PATH,
            "detail": os.environ.get("CTF_PATH_DETAIL") or DEFAULT_DETAIL_PATH,
            "attempt": os.environ.get("CTF_PATH_ATTEMPT") or DEFAULT_ATTEMPT_PATH,
            "instance": os.environ.get("CTF_PATH_INSTANCE") or DEFAULT_INSTANCE_PATH,
            "nonce_page": os.environ.get("CTF_PATH_NONCE_PAGE") or DEFAULT_NONCE_PAGE,
        }
        dynamic_types = DEFAULT_DYNAMIC_TYPES
        dyn_env = os.environ.get("CTF_DYNAMIC_TYPES")
        if dyn_env and dyn_env.strip():
            dynamic_types = tuple(t.strip() for t in dyn_env.split(",") if t.strip())
        instance_wait = DEFAULT_INSTANCE_WAIT
        wait_env = os.environ.get("CTF_INSTANCE_WAIT_S")
        if wait_env and wait_env.strip().isdigit():
            instance_wait = int(wait_env.strip())

        if store_root is not None:
            cfg_path = Path(store_root) / "arena.json"
            if cfg_path.exists():
                try:
                    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError) as exc:
                    raise ArenaError(f"cannot read arena config {cfg_path}: {exc}") from exc
                if not isinstance(cfg, dict):
                    raise ArenaError(f"arena config {cfg_path} must be a JSON object")
                if isinstance(cfg.get("base_url"), str) and cfg["base_url"].strip():
                    base_url = cfg["base_url"].strip()
                raw = cfg.get("cookie")
                if isinstance(raw, str) and raw.strip():
                    raw = raw.strip()
                    cookie = (os.environ.get(raw[4:].strip(), "") or cookie) \
                        if raw.startswith("ENV:") else raw
                if isinstance(cfg.get("timeout"), int) and cfg["timeout"] > 0:
                    timeout = cfg["timeout"]
                if isinstance(cfg.get("paths"), dict):
                    for key, val in cfg["paths"].items():
                        if isinstance(val, str) and val.strip():
                            paths[key] = val.strip()
                dyn = cfg.get("dynamic_types")
                if isinstance(dyn, list) and dyn:
                    dynamic_types = tuple(str(t) for t in dyn)
                if isinstance(cfg.get("instance_wait"), int) and cfg["instance_wait"] >= 0:
                    instance_wait = cfg["instance_wait"]

        if not base_url:
            raise ArenaError(
                "no CTFd base_url — set CTF_BASE_URL or write .sapper/arena.json"
            )
        return cls(base_url, cookie, timeout, paths, dynamic_types, instance_wait)

    # -- transport ---------------------------------------------------------
    def _fetch_nonce(self) -> str:
        url = self.base_url + self.path_nonce_page
        req = urllib.request.Request(
            url, headers={"Cookie": self.cookie, "Accept": "text/html"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                html = resp.read().decode("utf-8", "replace")
        except (urllib.error.HTTPError, urllib.error.URLError) as exc:
            raise ArenaError(f"cannot fetch CSRF nonce from {url}: {exc}") from exc
        m = _NONCE_RE.search(html)
        if not m:
            raise ArenaError(
                f"no csrfNonce found on {url} — is the cookie valid / the page reachable?")
        return m.group(1)

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 body: dict | None = None, _retried: bool = False) -> object:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        if method in ("POST", "PATCH", "DELETE", "PUT") and self._nonce is None:
            self._nonce = self._fetch_nonce()
        data = None
        headers = {
            "Cookie": self.cookie,
            "Accept": "application/json",
        }
        if self._nonce:
            headers["CSRF-Token"] = self._nonce
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif method in ("POST", "PATCH", "DELETE", "PUT"):
            # CTFd's CSRF middleware rejects state-changing requests without
            # a JSON body (seen live: DELETE -> 403 without Content-Type/body).
            data = b"{}"
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8", "replace")[:600]
            # nonce expired / cookie invalid → refresh once and retry
            if exc.code in (400, 403) and not _retried and method != "GET":
                self._nonce = None
                try:
                    self._nonce = self._fetch_nonce()
                except ArenaError:
                    pass
                if self._nonce:
                    return self._request(method, path, params=params, body=body,
                                         _retried=True)
            code = None
            message = raw_err
            detail = {}
            try:
                payload = json.loads(raw_err)
                if isinstance(payload, dict):
                    code = payload.get("code")
                    message = payload.get("message", raw_err)
                    detail = payload.get("detail") or {}
            except json.JSONDecodeError:
                if "login" in raw_err.lower() or "<!doctype html" in raw_err.lower():
                    message = "platform returned an HTML page (cookie expired?)"
            raise ArenaError(
                f"CTFd {method} {path} -> HTTP {exc.code}: {message}",
                code=code, status=exc.code, detail=detail,
            ) from exc
        except urllib.error.URLError as exc:
            raise ArenaError(f"CTFd cannot reach {url}: {exc.reason}") from exc
        if not raw.strip():
            return {}
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ArenaError(
                f"CTFd {path} returned non-JSON (cookie expired?): {raw[:200]}") from exc
        if isinstance(payload, dict) and payload.get("success") is False:
            raise ArenaError(
                f"CTFd {method} {path} failed: {payload.get('message', payload)}",
                detail=payload if isinstance(payload, dict) else {},
            )
        return payload

    # -- helpers ------------------------------------------------------------
    @staticmethod
    def _data(payload: object) -> object:
        """CTFd wraps payloads as {"success": true, "data": ...}."""
        if isinstance(payload, dict) and "data" in payload and "success" in payload:
            return payload["data"]
        return payload

    @staticmethod
    def _extract_addrs(obj: object) -> list[str]:
        """Walk any JSON value, strip HTML, collect host:port / URL strings."""
        found: list[str] = []

        def visit(v: object) -> None:
            if isinstance(v, str):
                # URLs often live INSIDE tag attributes (<a href="...">), so
                # scan the raw string first, then the tag-stripped text.
                for rx in _ADDR_RES:
                    for m in rx.finditer(v):
                        s = m.group(0).rstrip(".,;)")
                        if s not in found:
                            found.append(s)
                text = _HTML_TAG_RE.sub(" ", v)
                for rx in _ADDR_RES:
                    for m in rx.finditer(text):
                        s = m.group(0).rstrip(".,;)")
                        if s not in found:
                            found.append(s)
                # "nc host port" / "host port" — normalize to host:port
                for m in _HOST_PORT_RE.finditer(text):
                    s = f"{m.group(1)}:{m.group(2)}"
                    if s not in found:
                        found.append(s)
            elif isinstance(v, list):
                for item in v:
                    visit(item)
            elif isinstance(v, dict):
                for item in v.values():
                    visit(item)

        visit(obj)
        return found

    def _code(self, unique_code: str) -> int:
        try:
            return int(str(unique_code))
        except (TypeError, ValueError):
            raise ArenaError(f"invalid CTFd challenge id {unique_code!r}")

    # -- the five endpoints (duck-typed with ArenaClient) --------------------
    def list_challenges(self) -> list[dict]:
        data = self._data(self._request("GET", self.path_list))
        if not isinstance(data, list):
            raise ArenaError(f"challenges endpoint returned {type(data).__name__}, expected list")
        items = [item for item in data if isinstance(item, dict) and "id" in item]
        # The player list endpoint omits the description — pull it from the
        # detail endpoint, but only for reasonably-sized lists: a 2000+
        # challenge platform would otherwise spend minutes per board refresh
        # (bench fetches the detail again in start_challenge anyway).
        details: dict[int, dict] = {}
        limit_env = os.environ.get("CTF_LIST_DETAILS")
        try:
            limit = int(limit_env) if limit_env and limit_env.strip() else DETAIL_ENRICH_LIMIT
        except ValueError:
            limit = DETAIL_ENRICH_LIMIT
        if len(items) <= limit:
            def fetch_detail(item: dict) -> tuple[int, dict]:
                cid = int(item["id"])
                try:
                    return cid, self._challenge_detail(cid)
                except ArenaError:
                    return cid, {}

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                for cid, detail in pool.map(fetch_detail, items):
                    details[cid] = detail

        out = []
        for item in items:
            detail = details.get(int(item["id"]), {})
            out.append({
                "unique_code": str(item["id"]),
                "name": item.get("name"),
                "description": detail.get("description")
                or item.get("description") or item.get("name") or "",
                "connection_info": detail.get("connection_info") or "",
                "category": item.get("category"),
                "difficulty": item.get("category"),
                "type": item.get("type"),
                "is_completed": bool(item.get("solved_by_me")),
                "flag_count": 1,
                "correct_flag_count": 1 if item.get("solved_by_me") else 0,
            })
        return out

    def _challenge_detail(self, code: int) -> dict:
        path = self.path_detail.replace("{id}", str(code))
        data = self._data(self._request("GET", path))
        if not isinstance(data, dict):
            raise ArenaError(f"challenge detail for {code} returned {type(data).__name__}")
        return data

    def _instance_status(self, code: int) -> dict:
        data = self._data(self._request(
            "GET", self.path_instance, params={"challenge_id": code}))
        return data if isinstance(data, dict) else {}

    def _instance_running(self, status: dict) -> bool:
        return bool(status) and (
            "remaining_time" in status or "user_access" in status
            or bool(self._extract_addrs(status)))

    def start_challenge(self, unique_code: str) -> dict:
        code = self._code(unique_code)
        detail = self._challenge_detail(code)
        ctype = str(detail.get("type") or "")
        if ctype in self.dynamic_types:
            status = self._instance_status(code)
            if not self._instance_running(status):
                boot = self._data(self._request(
                    "POST", self.path_instance, params={"challenge_id": code},
                    body={"challenge_id": code}))
                status = boot if isinstance(boot, dict) else {}
                deadline = time.time() + self.instance_wait
                while not self._instance_running(status) and time.time() < deadline:
                    time.sleep(2)
                    status = self._instance_status(code)
            addrs = self._extract_addrs(status)
            if not addrs:
                raise ArenaError(
                    f"instance for challenge {code} started but no address found: "
                    f"{json.dumps(status, ensure_ascii=False)[:300]}")
            return {"container_addr": addrs, "instance": status,
                    "description": detail.get("description") or "",
                    "connection_info": detail.get("connection_info") or ""}
        # static challenge: connection info lives in the description / connection_info
        addrs = self._extract_addrs({
            "connection_info": detail.get("connection_info"),
            "description": detail.get("description"),
        })
        return {"container_addr": addrs, "type": ctype,
                "description": detail.get("description") or "",
                "connection_info": detail.get("connection_info") or ""}

    def submit_flag(self, unique_code: str, flag: str) -> dict:
        if not isinstance(flag, str) or not flag.strip():
            raise ArenaError("cannot submit an empty flag")
        code = self._code(unique_code)
        payload = self._request("POST", self.path_attempt, body={
            "challenge_id": code, "submission": flag.strip()})
        data = self._data(payload)
        status = str((data or {}).get("status", "")).lower() \
            if isinstance(data, dict) else ""
        correct = status in ("correct", "already_correct")
        return {
            "correct": correct,
            "awarded": 0,
            "status": status or "unknown",
            "raw": data,
        }

    def close_challenge(self, unique_code: str) -> dict:
        code = self._code(unique_code)
        status = self._instance_status(code)
        if not self._instance_running(status):
            return {}  # static challenge or no live instance — nothing to close
        reply = self._request("DELETE", self.path_instance,
                              params={"challenge_id": code})
        return reply if isinstance(reply, dict) else {"raw": reply}

    def get_hint(self, unique_code: str) -> dict:
        return {}
