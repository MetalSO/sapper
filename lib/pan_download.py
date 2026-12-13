#!/usr/bin/env python3
"""
pan_download — external-tool attachment downloader for sapper.

Current scope: Baidu Netdisk share links found in LTSec Jeopardy challenge
content. The heavy protocol work is delegated to BaiduPCS-Go. you-get / yt-dlp
can be explicitly selected when a deployment provides suitable extractor
support, or an explicit command template can be used. No Python package
dependency is introduced.

Environment:
    SAPPER_PAN_DOWNLOADER   auto | baidupcs | you-get | yt-dlp | executable name
    SAPPER_PAN_DOWNLOAD_CMD custom command template using {url}, {password},
                            {dest}, {python}; overrides tool auto-detection
    BAIDUPCS_COOKIES        Baidu cookies used for `BaiduPCS-Go login -cookies=...`
    BAIDUPCS_CONFIG_HOME    isolated BaiduPCS-Go config/home directory
    YOUGET_COOKIES          optional cookies file passed to you-get
    YTDLP_COOKIES           optional cookies file passed to yt-dlp
    SAPPER_PAN_TIMEOUT_S    per-attachment timeout, default 900 seconds
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.parse

DEFAULT_TIMEOUT = 900
BAIDU_URL_RE = re.compile(
    r"https?://(?:pan|yun)\.baidu\.com/(?:s/[A-Za-z0-9_-]+|share/init\?[^\s\"'<>]+)",
    re.IGNORECASE,
)
PASSWORD_RE = re.compile(
    r"(?:提取码|提取密码|密码|pwd)\s*[:：=]?\s*([A-Za-z0-9]{4})",
    re.IGNORECASE,
)
BAIDUPCS_NAMES = ("BaiduPCS-Go", "baidupcs-go", "baidupcs")


class PanDownloadError(Exception):
    """Attachment download failed in a way safe to show to the commander."""


def extract_baidu_attachment_refs(text: object) -> list[dict]:
    """Extract Baidu share URLs and nearby extraction codes from free text."""
    if not isinstance(text, str) or not text:
        return []
    refs: list[dict] = []
    seen: set[str] = set()
    for match in BAIDU_URL_RE.finditer(text):
        url = match.group(0).rstrip(".,;:，。；：)）]】")
        password = ""
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        values = query.get("pwd") or query.get("password")
        if values and values[0]:
            password = values[0].strip()
        if not password:
            nearby = text[match.end():match.end() + 160]
            pwd_match = PASSWORD_RE.search(nearby)
            if pwd_match:
                password = pwd_match.group(1)
        if url not in seen:
            seen.add(url)
            refs.append({"type": "baidu_pan", "url": url, "password": password})
    return refs


def _with_password(url: str, password: str) -> str:
    if not password:
        return url
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(key.lower() == "pwd" for key, _ in query):
        query.append(("pwd", password))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path,
         urllib.parse.urlencode(query), parts.fragment)
    )


def _visible_files(dest: Path) -> list[Path]:
    if not dest.exists():
        return []
    files: list[Path] = []
    for path in dest.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(dest)
        if any(part.startswith(".") for part in rel.parts):
            continue
        files.append(path)
    return sorted(files)


def _append_log(dest: Path, message: str) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with (dest / ".download.log").open("a", encoding="utf-8") as fh:
        fh.write(message.rstrip() + "\n")


def _run(command: list[str], *, cwd: Path, dest: Path, timeout: int,
         env: dict | None = None, log_command: bool = True) -> subprocess.CompletedProcess:
    if log_command:
        _append_log(dest, "$ " + " ".join(shlex.quote(arg) for arg in command))
    started = time.time()
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise PanDownloadError(f"download timed out after {timeout}s") from exc
    except OSError as exc:
        raise PanDownloadError(f"cannot execute {command[0]}: {exc}") from exc
    elapsed = time.time() - started
    if result.stdout.strip():
        _append_log(dest, result.stdout)
    if result.stderr.strip():
        _append_log(dest, result.stderr)
    _append_log(dest, f"[exit {result.returncode}, {elapsed:.1f}s]")
    return result


def _find_tool(preferred: str = "auto") -> str | None:
    preferred = (preferred or "auto").strip()
    lowered = preferred.lower()
    # Do not auto-fall-back to media downloaders: upstream you-get / yt-dlp do
    # not provide a general pan.baidu.com share extractor. They remain usable
    # when explicitly selected for a customized installation.
    names = BAIDUPCS_NAMES if lowered in (
        "auto", "baidupcs", "baidupcs-go", "baidupcs_go",
    ) else (preferred,)
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def _baidupcs_env(dest: Path) -> tuple[dict, Path]:
    env = os.environ.copy()
    cookies = os.environ.get("BAIDUPCS_COOKIES", "").strip()
    config_home = os.environ.get("BAIDUPCS_CONFIG_HOME", "").strip()
    if config_home:
        home = Path(config_home)
    elif cookies:
        home = dest / ".baidupcs-home"
    else:
        home = Path(os.environ.get("HOME", str(dest)))
    if cookies or config_home:
        home.mkdir(parents=True, exist_ok=True)
        env["HOME"] = str(home)
        env["XDG_CONFIG_HOME"] = str(home / ".config")
    return env, home


def _download_with_baidupcs(tool: str, ref: dict, dest: Path, timeout: int) -> None:
    env, _home = _baidupcs_env(dest)
    cookies = os.environ.get("BAIDUPCS_COOKIES", "").strip()
    if cookies:
        login = _run(
            [tool, "login", "-cookies=" + cookies],
            cwd=dest, dest=dest, timeout=min(timeout, 120), env=env,
            log_command=False,
        )
        if login.returncode != 0:
            raise PanDownloadError("BaiduPCS-Go login with BAIDUPCS_COOKIES failed")
    result = _run(
        [tool, "config", "set", "-savedir", str(dest)],
        cwd=dest, dest=dest, timeout=min(timeout, 120), env=env,
    )
    if result.returncode != 0:
        raise PanDownloadError("BaiduPCS-Go failed to set the download directory")
    command = [tool, "transfer", ref["url"]]
    if ref.get("password"):
        command.append(ref["password"])
    command.append("--download")
    result = _run(command, cwd=dest, dest=dest, timeout=timeout, env=env)
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    # RunShareTransfer reports many protocol/login failures as text and still
    # exits 0. Treat those as failures even when a previous attempt left files.
    if result.returncode != 0 or re.search(
            r"失败|not logged|no active user|login.*required", output, re.IGNORECASE):
        raise PanDownloadError("BaiduPCS-Go transfer --download failed")


def _download_with_media_tool(tool: str, ref: dict, dest: Path, timeout: int) -> None:
    name = Path(tool).name.lower()
    url = _with_password(ref["url"], str(ref.get("password") or ""))
    if "you-get" in name:
        command = [tool, "-o", str(dest), url]
        cookies = os.environ.get("YOUGET_COOKIES", "").strip()
        if cookies:
            command[1:1] = ["--cookies", cookies]
    elif "yt-dlp" in name:
        command = [tool, "-P", str(dest), url]
        cookies = os.environ.get("YTDLP_COOKIES", "").strip()
        if cookies:
            command[1:1] = ["--cookies", cookies]
    else:
        raise PanDownloadError(f"unsupported downloader tool: {tool}")
    result = _run(command, cwd=dest, dest=dest, timeout=timeout)
    if result.returncode != 0:
        raise PanDownloadError(f"{Path(tool).name} failed to download the share link")


def _download_with_custom(template: str, ref: dict, dest: Path, timeout: int) -> None:
    values = {
        "url": ref["url"],
        "password": str(ref.get("password") or ""),
        "dest": str(dest),
        "python": sys.executable,
    }
    try:
        rendered = template.format(**values)
    except (KeyError, ValueError) as exc:
        raise PanDownloadError(f"invalid SAPPER_PAN_DOWNLOAD_CMD template: {exc}") from exc
    # Parse one consistent, shell-like template syntax on every host. With
    # posix=False, Windows shlex leaves double quotes in argv (for example
    # '"C:\\Python\\python.exe"'), which then becomes a nonexistent filename.
    # Placeholders containing paths should therefore always be quoted.
    command = shlex.split(rendered, posix=True)
    if not command:
        raise PanDownloadError("SAPPER_PAN_DOWNLOAD_CMD is empty")
    result = _run(command, cwd=dest, dest=dest, timeout=timeout)
    if result.returncode != 0:
        raise PanDownloadError("custom attachment download command failed")


def download_ref(ref: dict, dest: Path, *, tool: str = "auto",
                 timeout: int = DEFAULT_TIMEOUT) -> list[str]:
    """Download one attachment reference and return visible relative paths."""
    if not isinstance(ref, dict) or not ref.get("url"):
        raise PanDownloadError("attachment reference needs a url")
    dest.mkdir(parents=True, exist_ok=True)
    template = os.environ.get("SAPPER_PAN_DOWNLOAD_CMD", "").strip()
    if template:
        _download_with_custom(template, ref, dest, timeout)
    else:
        executable = _find_tool(tool)
        if not executable:
            raise PanDownloadError(
                "no attachment downloader found; install BaiduPCS-Go or set "
                "SAPPER_PAN_DOWNLOAD_CMD"
            )
        name = Path(executable).name.lower()
        if any(marker in name for marker in ("baidupcs", "baidupcs-go")):
            _download_with_baidupcs(executable, ref, dest, timeout)
        else:
            _download_with_media_tool(executable, ref, dest, timeout)
    files = _visible_files(dest)
    if not files:
        raise PanDownloadError("downloader exited successfully but produced no files")
    return [str(path.relative_to(dest)) for path in files]


def download_refs(refs: list[dict], dest: Path, *, tool: str = "auto",
                  timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Download all references, skipping completed or manually supplied files."""
    dest.mkdir(parents=True, exist_ok=True)
    failed_marker = dest / ".download.failed"
    existing = _visible_files(dest)
    if existing and not failed_marker.exists():
        return {
            "ok": True,
            "skipped": True,
            "files": [str(path.relative_to(dest)) for path in existing],
            "errors": [],
        }
    errors: list[str] = []
    files: list[str] = []
    for ref in refs:
        try:
            files = download_ref(ref, dest, tool=tool, timeout=timeout)
        except PanDownloadError as exc:
            errors.append(f"{ref.get('url', '<unknown>')}: {exc}")
    if errors:
        failed_marker.write_text("\n".join(errors) + "\n", encoding="utf-8")
        return {"ok": False, "skipped": False, "files": files, "errors": errors}
    failed_marker.unlink(missing_ok=True)
    return {"ok": True, "skipped": False, "files": files, "errors": []}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="download CTF challenge attachments")
    parser.add_argument("--refs-file", required=True,
                        help="JSON file containing an attachment reference list")
    parser.add_argument("--dest", required=True, help="attachment output directory")
    parser.add_argument("--tool", default=os.environ.get("SAPPER_PAN_DOWNLOADER", "auto"))
    parser.add_argument("--timeout", type=int,
                        default=int(os.environ.get("SAPPER_PAN_TIMEOUT_S", DEFAULT_TIMEOUT)))
    args = parser.parse_args(argv)
    try:
        refs = json.loads(Path(args.refs_file).read_text(encoding="utf-8"))
        if not isinstance(refs, list):
            raise PanDownloadError("refs file must contain a JSON list")
        result = download_refs(refs, Path(args.dest), tool=args.tool,
                               timeout=max(1, args.timeout))
    except (OSError, json.JSONDecodeError, PanDownloadError) as exc:
        result = {"ok": False, "skipped": False, "files": [], "errors": [str(exc)]}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
