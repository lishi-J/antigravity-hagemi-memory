#!/usr/bin/env python3
"""Antigravity Lifecycle Hook Handler for the Hagemi Memory plugin.

Supported events:
- SessionStart: Injects compact Hagemi Memory Frozen Session Snapshot.
- PreInvocation: Strictly gates on invocationNum == 0 and injects periodic
  memory & skill consolidation nudges with per-conversation debounce state.
- PostToolUse: Tracks skill usage when read_file accesses skills/<name>/SKILL.md.
- Stop: Incrementally indexes the session transcript into SQLite FTS5, enqueues
  it for review, and spawns detached background auto-review when eligible.
  Always returns {"decision": "allow"}.

Never crashes or emits non-JSON to stdout; logs diagnostics to stderr only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import traceback
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent
for _p in (str(PLUGIN_ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _configure_utf8_stdio() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _log_err(msg: str) -> None:
    try:
        sys.stderr.write(f"[hagemi-memory hook] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _import_storage():
    try:
        from scripts import config as cfg_mod
        from scripts.db import MemoryDB
        from scripts.store import MemoryStore
        return cfg_mod, MemoryDB, MemoryStore
    except ImportError:
        import config as cfg_mod
        from db import MemoryDB
        from store import MemoryStore
        return cfg_mod, MemoryDB, MemoryStore


def _import_auto_review():
    try:
        from scripts.auto_review import spawn_background_review
        return spawn_background_review
    except ImportError:
        from auto_review import spawn_background_review
        return spawn_background_review


SKILL_PATH_RE = re.compile(
    r"(?:^|/)skills/([^/]+)/SKILL\.md$",
    flags=re.IGNORECASE,
)


def _extract_workspace(payload: dict[str, Any]) -> str:
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for p in ws_paths:
            if isinstance(p, str) and p.strip():
                return p.strip()
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    return ""


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        _log_err(f"Failed reading state file {path}: {exc}")
        return {}


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    os.replace(tmp_path, path)


def _default_empty_snapshot(workspace_path: str) -> str:
    ws_line = f"\n- PROJECT (`{workspace_path}`): 0 / 2200 chars (0%)" if workspace_path else ""
    return (
        "[Hagemi Memory — Frozen Session Snapshot]\n"
        "- USER: 0 / 1375 chars (0%)\n"
        "- MEMORY: 0 / 2200 chars (0%)"
        f"{ws_line}\n"
        "Hagemi Memory (`hagemi-memory`) tools (`memory_read`, `memory_add`, `memory_replace`, "
        "`vault_save`, `vault_search`, `session_search`, `auto_review_run`, `memory_status`) are ready."
    )


def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    _, _, MemoryStore = _import_storage()
    workspace_path = _extract_workspace(payload)
    store = MemoryStore()
    try:
        try:
            store.ensure_default_seed()
        except Exception as exc:
            _log_err(f"Default seed check failed (non-fatal): {exc}")
        snapshot = store.render_frozen_snapshot(workspace_path or None)
        try:
            store.sync_user_rule()
        except Exception as exc:
            _log_err(f"User rule sync failed (non-fatal): {exc}")
    finally:
        db = getattr(store, "db", None)
        if db is not None and hasattr(db, "close"):
            try:
                db.close()
            except Exception:
                pass

    if not isinstance(snapshot, str) or not snapshot.strip():
        snapshot = _default_empty_snapshot(workspace_path)

    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": snapshot,
                }
            }
        ]
    }


def _nudge_state_path(payload: dict[str, Any], data_dir: Path) -> Path:
    artifact_dir = payload.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir.strip():
        return Path(artifact_dir.strip()) / "scratch" / ".hagemi_nudge_state.json"
    return data_dir / ".nudge_state.json"


def handle_pre_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    # STRICTLY gate on integer invocationNum == 0 so follow-up tool loops never
    # incur disk/config overhead or duplicate nudges. Note: proto3 protojson
    # may omit default scalar int32 invocationNum = 0 on turn start, so treat
    # omitted invocationNum as 0 only for valid hook payloads (fail-open on {}).
    if "invocationNum" in payload:
        inv_num = payload.get("invocationNum")
        if isinstance(inv_num, bool) or inv_num != 0:
            return {}
    else:
        has_conv = bool(str(payload.get("conversationId") or "").strip())
        if not (has_conv or payload.get("hookEventName") == "PreInvocation"):
            return {}

    cfg_mod, _, _ = _import_storage()
    data_dir = Path(cfg_mod.get_data_dir())
    cfg = cfg_mod.load_config(data_dir)
    interval = int(getattr(cfg, "nudge_interval_turns", 8))
    if interval <= 0:
        return {}

    conv_id = str(payload.get("conversationId") or "").strip() or "__default__"
    state_path = _nudge_state_path(payload, data_dir)
    state = _read_json_file(state_path)
    conversations = state.get("conversations")
    if not isinstance(conversations, dict):
        conversations = {}
        state["conversations"] = conversations

    entry = conversations.get(conv_id)
    if not isinstance(entry, dict):
        entry = {"turns": 0, "last_nudged_turn": 0}

    turns = int(entry.get("turns", 0)) + 1
    last_nudged = int(entry.get("last_nudged_turn", 0))
    should_nudge = turns > 0 and (turns % interval == 0) and (last_nudged != turns)

    entry["turns"] = turns
    if should_nudge:
        entry["last_nudged_turn"] = turns
    conversations[conv_id] = entry

    if len(conversations) > 200:
        keep_keys = list(conversations.keys())[-200:]
        state["conversations"] = {k: conversations[k] for k in keep_keys}

    try:
        _write_json_atomic(state_path, state)
    except Exception as exc:
        _log_err(f"Failed persisting nudge state at {state_path}: {exc}")

    if not should_nudge:
        return {}

    nudge_text = (
        f"[Hagemi Memory Nudge — Turn {turns}] "
        "Quietly check whether this session revealed durable user preferences (`user`), "
        "cross-project insights (`memory`), workspace facts (`project`), detailed technical "
        "notes (`vault_save`), or a reusable workflow worth capturing as a skill (`skill_audit`). "
        "If nothing durable emerged, ignore this nudge and do not call memory tools."
    )
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": nudge_text,
                }
            }
        ]
    }


def _extract_skill_from_path(raw_path: str) -> str | None:
    if not raw_path:
        return None
    normalized = raw_path.replace("\\", "/").strip()
    match = SKILL_PATH_RE.search(normalized)
    if not match:
        return None
    skill_name = match.group(1).strip()
    if not skill_name or skill_name.startswith(".") or skill_name == "_archived":
        return None
    return skill_name


def handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("error"):
        return {}

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {}

    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {}

    raw_path = ""
    for key in ("Path", "path", "AbsolutePath", "FilePath", "filePath"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            raw_path = val.strip()
            break

    skill_name = _extract_skill_from_path(raw_path)
    if not skill_name:
        return {}

    _, MemoryDB, _ = _import_storage()
    db = MemoryDB()
    try:
        db.skill_record_use(skill_name, raw_path, source="hook")
    finally:
        if hasattr(db, "close"):
            try:
                db.close()
            except Exception:
                pass
    return {}


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    transcript_path = str(payload.get("transcriptPath") or "").strip()
    if transcript_path and Path(transcript_path).is_file():
        conv_id = str(payload.get("conversationId") or "").strip()
        if not conv_id:
            digest = hashlib.sha256(transcript_path.encode("utf-8")).hexdigest()[:12]
            conv_id = f"session-{digest}"
        workspace_path = _extract_workspace(payload)
        model_name = str(payload.get("modelName") or "").strip()

        cfg_mod, MemoryDB, _ = _import_storage()
        db = MemoryDB()
        should_spawn = False
        data_dir = db.data_dir
        try:
            indexed = db.index_transcript(conv_id, transcript_path, workspace_path, model_name)
            if indexed.get("ok") and int(indexed.get("new_turns", 0)) > 0:
                cfg = cfg_mod.load_config(data_dir)
                ar = cfg.auto_review
                if ar.is_active():
                    rq = db.review_queue_get(conv_id)
                    pending_turns = (
                        int(rq.get("new_turns", 0))
                        if isinstance(rq, dict)
                        else int(indexed.get("new_turns", 0))
                    )
                    if max(pending_turns, int(indexed.get("new_turns", 0))) >= int(ar.min_new_turns):
                        should_spawn = True
        finally:
            if hasattr(db, "close"):
                try:
                    db.close()
                except Exception:
                    pass

        if should_spawn:
            try:
                spawn_background_review = _import_auto_review()
                spawn_background_review(conv_id, workspace_path, data_dir=data_dir)
            except Exception as exc:
                _log_err(f"Background auto-review spawn failed (non-fatal): {exc}")

    # Always allow stopping so we never trap the user in a continuation loop.
    return {"decision": "allow"}


def dispatch_event(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    if event == "SessionStart":
        return handle_session_start(payload)
    if event == "PreInvocation":
        return handle_pre_invocation(payload)
    if event == "PostToolUse":
        return handle_post_tool_use(payload)
    if event == "Stop":
        return handle_stop(payload)
    return {}


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    args = sys.argv[1:] if argv is None else argv
    event = args[0].strip() if args else ""

    payload: dict[str, Any] = {}
    try:
        raw_stdin = sys.stdin.read()
        if raw_stdin and raw_stdin.strip():
            parsed = json.loads(raw_stdin)
            if isinstance(parsed, dict):
                payload = parsed
    except Exception as exc:
        _log_err(f"Invalid JSON on stdin: {exc}")

    if not event:
        event = str(payload.get("hookEventName") or "").strip()

    try:
        result = dispatch_event(event, payload)
    except Exception as exc:
        _log_err(f"Unhandled error in {event or 'unknown'}: {exc}\n{traceback.format_exc()}")
        result = {"decision": "allow"} if event == "Stop" else {}

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
