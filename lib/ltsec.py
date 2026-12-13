#!/usr/bin/env python3
"""
ltsec — LTSec/SECMATCH theory-competition client for sapper (X-Token auth).

Duck-typed with lib/arena.py's ArenaClient. Theory questions are exposed as
static challenges: start_challenge returns the question/options and no
container address; submit_flag saves one answer through task/commit;
close_challenge is deliberately a no-op (it must NOT submit the whole paper).

Environment:
    LTSEC_BASE_URL       default https://jdxab.ltsec.com
    LTSEC_TOKEN          JWT sent verbatim in the X-Token header (required)
    LTSEC_MATCH_HASH     match UUID sent as the hash query parameter (required
                         unless LTSEC_MATCH_URL is set)
    LTSEC_MATCH_URL      optional: the browser match link; its UUID is used as
                         the hash when LTSEC_MATCH_HASH is absent
    LTSEC_COOKIE         optional auxiliary Cookie header (not required auth)
    LTSEC_PATH_TASK      default /api/v1/match/theory/task
    LTSEC_PATH_COMMIT    default /api/v1/match/theory/task/commit
    LTSEC_PATH_SUBMIT    default /api/v1/match/theory/task/submit
    LTSEC_PATH_INFO      default /api/v1/match/theory/info

The optional .sapper/arena.json accepts platform=ltsec plus base_url, token,
match_hash, cookie, timeout and paths. String values prefixed with ENV: are
read from that environment variable. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_TIMEOUT = 30
DEFAULT_BASE_URL = "https://jdxab.ltsec.com"
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")


def match_hash_from(value: str) -> str:
    """Return the match hash from a bare UUID or from a browser match link.

    Any UUID found in the string is accepted; a string without one is returned
    trimmed so the server (or the caller's validation) can reject it.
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

DEFAULT_PATHS = {
    "task": "/api/v1/match/theory/task",
    "commit": "/api/v1/match/theory/task/commit",
    "submit": "/api/v1/match/theory/task/submit",
    "info": "/api/v1/match/theory/info",
}
TYPE_NAMES = {
    1: "judge",
    2: "single",
    3: "multiple",
    4: "write",
    5: "answer",
}


class ArenaError(Exception):
    """User-facing platform failure (bad config, HTTP error, bad payload)."""

    def __init__(self, message: str, *, code: str | None = None,
                 status: int | None = None, detail: dict | None = None):
        self.code = code
        self.status = status
        self.detail = detail or {}
        super().__init__(message)


class LtsecClient:
    """Synchronous LTSec theory API client (stdlib only, X-Token auth)."""

    def __init__(self, base_url: str, token: str, match_hash: str,
                 timeout: int = DEFAULT_TIMEOUT, paths: dict | None = None,
                 cookie: str = ""):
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
        self.paths = dict(DEFAULT_PATHS)
        for key, value in (paths or {}).items():
            if key in self.paths and isinstance(value, str) and value.strip():
                self.paths[key] = value.strip()
        self._task_data: dict | None = None
        self._questions: dict[str, dict] = {}

    @classmethod
    def load(cls, store_root: Path | None = None) -> "LtsecClient":
        base_url = os.environ.get("LTSEC_BASE_URL") or DEFAULT_BASE_URL
        token = os.environ.get("LTSEC_TOKEN") or ""
        match_hash = match_hash_from_env()
        cookie = os.environ.get("LTSEC_COOKIE") or ""
        timeout = DEFAULT_TIMEOUT
        paths = {
            key: os.environ.get("LTSEC_PATH_" + key.upper()) or default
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
                if isinstance(cfg.get("paths"), dict):
                    for key, value in cfg["paths"].items():
                        if isinstance(value, str) and value.strip():
                            paths[key] = value.strip()
        return cls(base_url, token, match_hash, timeout, paths, cookie)

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 body: dict | None = None) -> object:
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
                f"LTSec {method} {path} -> HTTP {exc.code}: {message}",
                code=str(code) if code is not None else None,
                status=exc.code, detail=detail,
            ) from exc
        except urllib.error.URLError as exc:
            raise ArenaError(f"LTSec cannot reach {url}: {exc.reason}") from exc
        if not raw.strip():
            return {}
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ArenaError(
                f"LTSec {path} returned non-JSON (X-Token expired?): {raw[:200]}") from exc
        if isinstance(payload, dict) and "code" in payload and payload.get("code") != 1:
            raise ArenaError(
                f"LTSec {method} {path} failed: "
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
    def _answered(value: object) -> bool:
        if isinstance(value, list):
            return bool(value)
        return value is not None and bool(str(value).strip())

    @staticmethod
    def _description(question: dict) -> str:
        text = str(question.get("question") or "")
        options = question.get("option")
        if isinstance(options, dict) and options:
            text += "\n" + "\n".join(f"{key}. {value}" for key, value in options.items())
        return text

    def _load_task(self, *, refresh: bool = False) -> dict:
        if self._task_data is not None and not refresh:
            return self._task_data
        payload = self._request("GET", self.paths["task"],
                                params={"hash": self.match_hash})
        data = self._data(payload)
        if not isinstance(data, dict) or not isinstance(data.get("paper"), dict):
            raise ArenaError("LTSec theory task returned no paper object")
        questions: dict[str, dict] = {}
        for type_key, items in data["paper"].items():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict) or "id" not in item:
                    continue
                question = dict(item)
                try:
                    qtype = int(question.get("type") or type_key)
                except (TypeError, ValueError):
                    qtype = 0
                question["type"] = qtype
                questions[str(question["id"])] = question
        self._task_data = data
        self._questions = questions
        return data

    @staticmethod
    def _code(unique_code: str) -> str:
        try:
            value = int(str(unique_code))
        except (TypeError, ValueError):
            raise ArenaError(f"invalid LTSec theory question id {unique_code!r}")
        if value <= 0:
            raise ArenaError(f"invalid LTSec theory question id {unique_code!r}")
        return str(value)

    def _question(self, unique_code: str, *, refresh: bool = False) -> dict:
        code = self._code(unique_code)
        self._load_task(refresh=refresh)
        question = self._questions.get(code)
        if question is None and not refresh:
            self._load_task(refresh=True)
            question = self._questions.get(code)
        if question is None:
            raise ArenaError(f"LTSec theory question {code} was not found in this paper")
        return question

    def list_challenges(self) -> list[dict]:
        data = self._load_task(refresh=True)
        submitted = bool(data.get("submit"))
        out = []
        for code, question in self._questions.items():
            qtype = int(question.get("type") or 0)
            result = question.get("result")
            answered = self._answered(question.get("user_answer"))
            title = str(question.get("question") or f"theory-{code}")
            out.append({
                "unique_code": code,
                "name": title[:80],
                "description": self._description(question),
                "connection_info": "",
                "category": question.get("classify") or "theory",
                "difficulty": TYPE_NAMES.get(qtype, str(qtype)),
                "type": "theory_" + TYPE_NAMES.get(qtype, str(qtype)),
                "score": question.get("score", 0),
                "is_completed": submitted or answered or result == 1,
                "flag_count": 1,
                "correct_flag_count": 1 if result == 1 else 0,
                "user_answer": question.get("user_answer"),
                "paper_submitted": submitted,
            })
        return out

    def start_challenge(self, unique_code: str) -> dict:
        question = self._question(unique_code, refresh=True)
        return {
            "container_addr": [],
            "type": "theory_" + TYPE_NAMES.get(int(question.get("type") or 0), "unknown"),
            "description": self._description(question),
            "connection_info": "",
            "question": question,
            "paper_submitted": bool((self._task_data or {}).get("submit")),
        }

    def _normalize_answer(self, question: dict, value: object) -> object:
        qtype = int(question.get("type") or 0)
        options = question.get("option") if isinstance(question.get("option"), dict) else {}
        if qtype == 3:
            if isinstance(value, str):
                text = value.strip()
                parsed = None
                if text.startswith("["):
                    try:
                        parsed = json.loads(text)
                    except json.JSONDecodeError:
                        parsed = None
                if isinstance(parsed, list):
                    value = parsed
                elif "," in text:
                    value = [part.strip() for part in text.split(",") if part.strip()]
                elif len(text) > 1 and all(part.upper() in options for part in text):
                    value = list(text)
                else:
                    value = [text]
            if not isinstance(value, list):
                raise ArenaError("multiple-choice answer must be a list or comma-separated options")
            answer = sorted({str(part).strip().upper() for part in value if str(part).strip()})
            if not answer:
                raise ArenaError("cannot submit an empty answer")
            unknown = [part for part in answer if options and part not in options]
            if unknown:
                raise ArenaError(f"answer options not present in question: {', '.join(unknown)}")
            return answer
        if isinstance(value, (list, dict)):
            raise ArenaError("single-answer theory question requires a scalar value")
        answer = str(value).strip()
        if not answer:
            raise ArenaError("cannot submit an empty answer")
        if qtype in (1, 2) and answer.upper() in options:
            answer = answer.upper()
        return answer

    def submit_flag(self, unique_code: str, flag: str) -> dict:
        """Save one theory answer; this does not finally submit the paper."""
        question = self._question(unique_code, refresh=True)
        if (self._task_data or {}).get("submit"):
            raise ArenaError("theory paper is already submitted",
                             code="already_submitted")
        answer = self._normalize_answer(question, flag)
        payload = self._request("POST", self.paths["commit"], body={
            "hash": self.match_hash,
            "task_id": int(question["id"]),
            "answer": answer,
        })
        data = self._data(payload)
        result = data.get("result") if isinstance(data, dict) else None
        status = "correct" if result == 1 else "incorrect" if result == 2 else "committed"
        return {
            "status": status,
            "awarded": question.get("score", 0) if status == "correct" else 0,
            "answer": answer,
            "raw": data,
        }

    def submit_paper(self, answers: list[dict] | None = None) -> dict:
        """Finally submit the paper. Never called by close_challenge."""
        self._load_task(refresh=True)
        if (self._task_data or {}).get("submit"):
            raise ArenaError("theory paper is already submitted",
                             code="already_submitted")
        normalized = []
        for item in answers or []:
            if not isinstance(item, dict) or "task_id" not in item or "answer" not in item:
                raise ArenaError("each answer needs task_id and answer fields")
            question = self._question(str(item["task_id"]))
            normalized.append({
                "task_id": int(question["id"]),
                "answer": self._normalize_answer(question, item["answer"]),
            })
        payload = self._request("POST", self.paths["submit"],
                                params={"hash": self.match_hash},
                                body={"answers": normalized})
        data = self._data(payload)
        return data if isinstance(data, dict) else {"raw": data}

    def get_info(self) -> dict:
        payload = self._request("GET", self.paths["info"],
                                params={"hash": self.match_hash})
        data = self._data(payload)
        return data if isinstance(data, dict) else {"raw": data}

    def close_challenge(self, unique_code: str) -> dict:
        self._code(unique_code)
        return {}

    def get_hint(self, unique_code: str) -> dict:
        self._code(unique_code)
        return {}
