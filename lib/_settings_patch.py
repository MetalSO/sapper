#!/usr/bin/env python3
"""
_settings_patch — idempotently add/remove fact-graph hooks in ANY Claude Code
settings.json (project-level `<dir>/.claude/settings.json` or user-level
`~/.claude/settings.json`). Called by `sapper enable`/`sapper disable` and by
`install.sh --global-hooks`.

A hook block looks like:

  {
    "hooks": {
      "SessionStart": [
        {"matcher": "", "hooks": [{"type":"command","command":"python3 /abs/sapper-hook.py sessionstart"}]}
      ],
      "UserPromptSubmit": [
        {"matcher": "", "hooks": [{"type":"command","command":"python3 /abs/sapper-hook.py userpromptsubmit"}]}
      ]
    }
  }

Rules:
  - Only adds if our command isn't already present (idempotent).
  - Never removes or alters hooks the user already has.
  - Backs up the file once before the first edit (<path>.bak).
  - On remove, deletes ONLY entries matching the generated command and arguments; leaves the
    rest (and the file's other keys) intact.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

MARKER = "sapper-hook.py"

# (hook event name, argv position passed to fg-hook)
HOOK_EVENTS = [
    ("SessionStart", "sessionstart"),
    ("UserPromptSubmit", "userpromptsubmit"),
]


def user_settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    return Path(base) / "settings.json"


def project_settings_path(project_dir: Path) -> Path:
    return project_dir / ".claude" / "settings.json"


def _cmd(hook_script: str, arg: str) -> str:
    # Use the same interpreter that runs us, and shell-quote the script path so
    # paths with spaces/metachars don't break or inject (review codex#6).
    import shlex
    py = shlex.quote(sys.executable or "python3")
    script = shlex.quote(hook_script)
    return f"{py} {script} {arg}"


def _unique_object(pairs: list) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _load_settings(settings_path: Path) -> dict:
    if not settings_path.exists():
        return {}
    try:
        raw = settings_path.read_text(encoding="utf-8-sig") or "{}"
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{settings_path} is not valid JSON ({exc.msg} at line {exc.lineno}). "
            f"Fix it by hand before re-running sapper setup."
        )
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{settings_path} is not valid UTF-8 ({exc}). "
            f"Fix it by hand before re-running sapper setup."
        )
    except ValueError as exc:
        raise ValueError(f"{settings_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{settings_path} must contain a JSON object at the top level")
    return data


def _validate_groups(hooks: dict, event: str) -> None:
    groups = hooks.get(event, [])
    if not isinstance(groups, list):
        raise ValueError(f"settings hooks.{event} must be a list")
    for idx, group in enumerate(groups):
        if not isinstance(group, dict):
            raise ValueError(f"settings hooks.{event}[{idx}] must be an object")
        hook_list = group.get("hooks", [])
        if not isinstance(hook_list, list):
            raise ValueError(f"settings hooks.{event}[{idx}].hooks must be a list")
        for hidx, hook in enumerate(hook_list):
            if not isinstance(hook, dict):
                raise ValueError(
                    f"settings hooks.{event}[{idx}].hooks[{hidx}] must be an object"
                )


@contextmanager
def _staged(path: Path, mode, write):
    """Finish and sync the temporary file before publishing it."""
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, mode, encoding=None if "b" in mode else "utf-8") as stream:
            write(stream)
            stream.flush()
            os.fsync(stream.fileno())
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def _backup_once(path: Path) -> None:
    """Publish a complete backup without following or replacing links."""
    backup = path.with_suffix(path.suffix + ".bak")
    if backup.is_symlink() or (backup.exists() and not backup.is_file()):
        raise ValueError(f"unsafe backup path: {backup}")
    if backup.exists():
        return

    def copy(dst):
        with path.open("rb") as src:
            shutil.copyfileobj(src, dst)

    with _staged(path, "wb", copy) as tmp:
        if os.name == "nt":
            # Windows rename is exclusive and also works on volumes without hard links.
            tmp.rename(backup)
        else:
            os.link(tmp, backup)


def _write_settings(path: Path, data: dict) -> None:
    def dump(stream):
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")

    with _staged(path, "w", dump) as tmp:
        if path.exists():
            shutil.copymode(path, tmp)
            _backup_once(path)
        os.replace(tmp, path)


def validate(settings_path: Path) -> dict:
    """Parse and structurally validate a Claude settings file without editing."""
    data = _load_settings(settings_path)
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("settings 'hooks' must be an object")
    for event, _arg in HOOK_EVENTS:
        _validate_groups(hooks, event)
    return data


@contextmanager
def _edit_lock(path: Path):
    # Keep a stable lock inode across atomic settings replacements.
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(f".{path.name}.lock").open("a+b") as fh:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        if path.is_symlink():
            raise ValueError(f"refusing to replace symlink: {path}")
        yield


def add(settings_path: Path, hook_script: str) -> tuple[bool, list[str]]:
    return _edit(settings_path, hook_script, adding=True)


def remove(settings_path: Path, hook_script: str = "") -> tuple[bool, list[str]]:
    """Remove only our hook entries from settings_path."""
    if not settings_path.exists():
        return False, [f"no {settings_path} — nothing to remove"]
    script = hook_script or str(Path(__file__).resolve().with_name(MARKER))
    return _edit(settings_path, script, adding=False)


def _edit(path: Path, script: str, *, adding: bool) -> tuple[bool, list[str]]:
    with _edit_lock(path):
        data = validate(path)
        hooks = data.setdefault("hooks", {})
        changed = False
        msgs = []
        for event, arg in HOOK_EVENTS:
            groups = hooks.get(event, [])
            entry = {"type": "command", "command": _cmd(script, arg)}
            if adding:
                if any(entry in g.get("hooks", []) for g in groups):
                    msgs.append(f"  = {event}: already present")
                    continue
                hooks.setdefault(event, []).append({"matcher": "", "hooks": [entry]})
                msgs.append(f"  + {event}: {arg}")
                changed = True
            elif groups:
                kept = []
                for group in groups:
                    items = group.get("hooks", [])
                    if entry in items:
                        changed = True
                        msgs.append(f"  - {event}: removed")
                        group["hooks"] = [h for h in items if h != entry]
                        if not group["hooks"]:
                            continue
                    kept.append(group)
                if kept:
                    hooks[event] = kept
                else:
                    del hooks[event]

        if changed:
            if not hooks:
                del data["hooks"]
            _write_settings(path, data)
            msgs.append(f"wrote {path}")
        elif adding:
            msgs.append(f"idempotent — nothing changed in {path}")
        else:
            msgs.append("no fact-graph hooks found to remove")
        return changed, msgs


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("add", "remove"):
        sys.stderr.write(
            "usage: _settings_patch.py {add|remove} <abs-sapper-hook.py> [settings.json]\n"
            "  (settings.json defaults to the user-level ~/.claude/settings.json)\n"
        )
        return 2
    # `add` requires the hook script path; `remove` can infer it (review codex#10)
    if argv[1] == "add" and len(argv) < 3:
        sys.stderr.write("usage: _settings_patch.py add <abs-sapper-hook.py> [settings.json]\n")
        return 2
    hook_script = str(Path(argv[2]).resolve()) if len(argv) >= 3 else ""
    target = Path(argv[3]) if len(argv) >= 4 else user_settings_path()
    fn = add if argv[1] == "add" else remove
    try:
        _, msgs = fn(target, hook_script)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"_settings_patch: {exc}\n")
        return 1
    for m in msgs:
        print(m)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
