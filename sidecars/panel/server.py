#!/usr/bin/env python3
"""Lightweight stdlib HTTP server for Hagemi Memory Aux Pane sidecar UI."""
from __future__ import annotations

import hmac
import json
import os
import re
import signal
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

PANEL_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = PANEL_DIR.parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

INDEX_HTML = PANEL_DIR / "index.html"
LOGO_SVG = PLUGIN_ROOT / "assets" / "logo.svg"
LOGO_PNG = PLUGIN_ROOT / "assets" / "logo.png"
PRELOAD_JS = Path.home() / ".gemini/antigravity/lib/node_modules/sidecar_sdk/preload.js"
MAX_JSON_BYTES = 256 * 1024
_WIN_URI = re.compile(r"^/[A-Za-z]:")
_LIMIT_RANGES: dict[str, tuple[int, int]] = {
    "user_char_limit": (200, 50000),
    "memory_char_limit": (200, 50000),
    "project_char_limit": (200, 50000),
    "nudge_interval_turns": (1, 100),
    "skill_stale_days": (1, 365),
    "skill_archive_days": (1, 730),
}

from scripts.auto_review import run_auto_review  # noqa: E402
from scripts.config import (  # noqa: E402
    get_data_dir,
    load_config,
    public_auto_review_dict,
    public_semantic_dict,
    save_config,
    workspace_id,
)
from scripts.db import MemoryDB  # noqa: E402
from scripts.review_runner import discover_skill_roots  # noqa: E402
from scripts.semantic import SemanticEngine  # noqa: E402
from scripts.store import MemoryStore  # noqa: E402


class _Err(Exception):
    def __init__(self, status: int, code: str, msg: str = "") -> None:
        super().__init__(msg or code)
        self.status, self.code, self.msg = status, code, msg or code


def _ws(raw: Any) -> str:
    val = str(raw or "").strip()
    if not val or not val.lower().startswith("file://"):
        return val
    u = urlparse(val)
    p = unquote(u.path or "")
    if u.netloc and u.netloc.lower() != "localhost":
        p = f"{u.netloc}{p}" if re.match(r"^[A-Za-z]:$", u.netloc) else f"//{u.netloc}{p}"
    elif _WIN_URI.match(p):
        p = p[1:]
    return (p.replace("/", "\\") if os.name == "nt" else p).strip()


def _tags(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    return [t.strip() for t in re.split(r"[,;\n]+", raw) if t.strip()] if isinstance(raw, str) else []


def _int(val: Any, name: str, default: int | None = None) -> int:
    if val is None or val == "":
        if default is not None:
            return default
        raise _Err(400, "invalid_args", f"Missing '{name}'.")
    if isinstance(val, bool):
        raise _Err(400, "invalid_args", f"Invalid '{name}'.")
    try:
        return int(val)
    except (TypeError, ValueError) as e:
        raise _Err(400, "invalid_args", f"Invalid '{name}'.") from e


def _limits_dict(cfg: Any) -> dict[str, Any]:
    res: dict[str, Any] = {k: getattr(cfg, k) for k in _LIMIT_RANGES}
    res["pin_user_to_rules"] = bool(getattr(cfg, "pin_user_to_rules", True))
    return res


def _parse_bool(val: Any, key: str) -> bool:
    if isinstance(val, bool):
        return val
    raise _Err(400, "invalid_limits", f"'{key}' must be a boolean.")


def _parse_limit(val: Any, key: str, lo: int, hi: int) -> int:
    err = f"'{key}' must be an integer between {lo} and {hi}."
    if isinstance(val, bool):
        raise _Err(400, "invalid_limits", err)
    if isinstance(val, int):
        iv = val
    elif isinstance(val, float) and val.is_integer():
        iv = int(val)
    elif isinstance(val, str) and val.strip():
        try:
            iv = int(val.strip())
        except ValueError as e:
            raise _Err(400, "invalid_limits", err) from e
    else:
        raise _Err(400, "invalid_limits", err)
    if not (lo <= iv <= hi):
        raise _Err(400, "invalid_limits", f"'{key}' must be between {lo} and {hi} (got {iv}).")
    return iv


class PanelServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], auth_token: str = "", data_dir: Path | None = None) -> None:
        self.auth_token, self.data_dir_override = auth_token, data_dir
        super().__init__(addr, PanelHandler)

    def resolve_data_dir(self) -> Path:
        if self.data_dir_override is not None:
            self.data_dir_override.mkdir(parents=True, exist_ok=True)
            return self.data_dir_override
        return get_data_dir()


class PanelHandler(BaseHTTPRequestHandler):
    server: PanelServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(self, code: int, ctype: str, data: bytes, half_close: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
            self.wfile.flush()
        if half_close:
            try:
                self.connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def _json(self, code: int, obj: Any, half_close: bool = False) -> None:
        self._send(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False).encode("utf-8"), half_close)

    def _auth(self, qs: dict[str, list[str]]) -> bool:
        tok = self.server.auth_token
        if not tok:
            return True
        h, q = self.headers.get("x-sidecar-token", ""), (qs.get("token") or [""])[0]
        return bool((h and hmac.compare_digest(h, tok)) or (q and hmac.compare_digest(q, tok)))

    def _body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return {}
        try:
            n = int(raw_len)
        except ValueError as e:
            raise _Err(400, "invalid_content_length") from e
        if n < 0:
            raise _Err(400, "invalid_content_length")
        if n > MAX_JSON_BYTES:
            raise _Err(413, "payload_too_large")
        if n == 0:
            return {}
        raw = self.rfile.read(n)
        if len(raw) > MAX_JSON_BYTES:
            raise _Err(413, "payload_too_large")
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise _Err(400, "invalid_json") from e
        if not isinstance(obj, dict):
            raise _Err(400, "invalid_json")
        return obj

    def _ctx(self) -> tuple[Path, Any, MemoryDB, MemoryStore]:
        d = self.server.resolve_data_dir()
        db = MemoryDB(d)
        return d, load_config(d), db, MemoryStore(d, db=db)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_HEAD(self) -> None:
        self._dispatch("GET")

    def do_PUT(self) -> None:
        self._json(405, {"ok": False, "error": "method_not_allowed"})

    def do_DELETE(self) -> None:
        self._json(405, {"ok": False, "error": "method_not_allowed"})

    def _dispatch(self, method: str) -> None:
        u = urlparse(self.path)
        path, qs = u.path or "/", parse_qs(u.query, keep_blank_values=True)
        try:
            if method == "GET":
                if path in ("/", "/index.html"):
                    return self._send(200, "text/html; charset=utf-8", INDEX_HTML.read_bytes())
                if path == "/preload.js":
                    return self._send(200, "text/javascript; charset=utf-8", PRELOAD_JS.read_bytes() if PRELOAD_JS.is_file() else b"")
                if path == "/logo.svg":
                    return self._send(200, "image/svg+xml", LOGO_SVG.read_bytes()) if LOGO_SVG.is_file() else self._send(404, "text/plain", b"not found")
                if path == "/logo.png":
                    return self._send(200, "image/png", LOGO_PNG.read_bytes()) if LOGO_PNG.is_file() else self._send(404, "text/plain", b"not found")
                if path == "/health":
                    return self._json(200, {"ok": True, "service": "hagemi-memory-panel"})

            if not path.startswith(("/api/", "/_sidecar/")):
                return self._json(404, {"ok": False, "error": "not_found"})
            if not self._auth(qs):
                return self._json(401, {"ok": False, "error": "unauthorized"})

            if method == "GET":
                fn = {
                    "/api/bootstrap": self._boot,
                    "/api/limits": self._lget,
                    "/api/search": self._search,
                    "/api/session": self._sess,
                    "/api/vector/config": self._vget,
                    "/api/auto-review/config": self._arget,
                }.get(path)
                return fn(qs) if fn else self._json(404, {"ok": False, "error": "not_found"})

            if method == "POST":
                if path == "/_sidecar/get-conversation-metadata":
                    self._body()
                    return self._json(200, {})
                body = self._body()
                fn = {
                    "/api/limits": self._lset,
                    "/api/memory/add": lambda b: self._mem("add", b),
                    "/api/memory/replace": lambda b: self._mem("replace", b),
                    "/api/memory/remove": lambda b: self._mem("remove", b),
                    "/api/memory/rollback": self._rollback,
                    "/api/vault/save": self._vsave,
                    "/api/vault/delete": self._vdel,
                    "/api/review/mark": self._rmark,
                    "/api/vector/config": self._vset,
                    "/api/vector/test": self._vtest,
                    "/api/vector/reindex": self._vreidx,
                    "/api/auto-review/config": self._arset,
                    "/api/auto-review/run": self._arrun,
                    "/api/candidates/resolve": self._cresolve,
                }.get(path)
                return fn(body) if fn else self._json(404, {"ok": False, "error": "not_found"})
            self._json(405, {"ok": False, "error": "method_not_allowed"})
        except _Err as e:
            self._json(e.status, {"ok": False, "error": e.code, "message": e.msg}, half_close=(e.status == 413))
        except Exception as e:
            self._json(500, {"ok": False, "error": "internal_error", "message": str(e)})

    def _boot(self, qs: dict[str, list[str]]) -> None:
        _, cfg, db, st = self._ctx()
        try:
            st.ensure_default_seed()
        except Exception:
            pass
        ws = _ws((qs.get("workspace") or [""])[0])
        stats = db.get_stats(workspace_path=ws or None)
        vec = stats.get("vector") or db.get_vector_stats(cfg)
        stats["vector"] = vec
        self._json(200, {
            "ok": True,
            "workspace": ws,
            "workspace_id": workspace_id(ws) if ws else "",
            "user": st.read("user"),
            "memory": st.read("memory"),
            "project": st.read("project", workspace_path=ws) if ws else None,
            "stats": stats,
            "vector": vec,
            "workspaces": db.list_workspaces(),
            "revisions": db.list_revisions(limit=30),
            "pending_reviews": db.review_queue_list(status="pending", limit=30),
            "skill_audit": db.skill_audit(skill_roots=discover_skill_roots(ws or None), stale_days=cfg.skill_stale_days, archive_days=cfg.skill_archive_days),
            "semantic": public_semantic_dict(cfg),
            "limits": _limits_dict(cfg),
            "user_rule": st.user_rule_status(),
            "auto_review": public_auto_review_dict(cfg),
            "review_candidates": db.candidate_list("pending", limit=30),
            "auto_review_runs": db.list_auto_review_runs(limit=10),
        })

    def _lget(self, _qs: dict[str, list[str]]) -> None:
        _, cfg, _, st = self._ctx()
        self._json(200, {"ok": True, "limits": _limits_dict(cfg), "user_rule": st.user_rule_status()})

    def _lset(self, b: dict[str, Any]) -> None:
        d, cfg, db, _ = self._ctx()
        src = b.get("limits") if isinstance(b.get("limits"), dict) else b
        updates: dict[str, Any] = {}
        for k, (lo, hi) in _LIMIT_RANGES.items():
            if k in src and src[k] is not None:
                updates[k] = _parse_limit(src[k], k, lo, hi)
        if "pin_user_to_rules" in src and src["pin_user_to_rules"] is not None:
            updates["pin_user_to_rules"] = _parse_bool(src["pin_user_to_rules"], "pin_user_to_rules")
        if updates:
            try:
                cfg = save_config(updates, data_dir=d)
            except ValueError as e:
                raise _Err(400, "invalid_limits", str(e)) from e
        st = MemoryStore(d, db=db)
        sync_res = st.sync_user_rule()
        ws = _ws(b.get("workspace_path") or b.get("workspace"))
        self._json(200, {
            "ok": True,
            "limits": _limits_dict(cfg),
            "user_rule": st.user_rule_status(),
            "user_rule_sync": sync_res,
            "memory": {
                "user": st.read("user"),
                "memory": st.read("memory"),
                "project": st.read("project", workspace_path=ws) if ws else None,
            },
        })

    def _mem(self, op: str, b: dict[str, Any]) -> None:
        _, _, _, st = self._ctx()
        t, ws, rsn = str(b.get("target") or ""), _ws(b.get("workspace_path")) or None, str(b.get("reason") or "sidecar_ui")
        if op == "add":
            r = st.add(t, str(b.get("content") or ""), workspace_path=ws, reason=rsn)
        elif op == "replace":
            r = st.replace(t, str(b.get("old_text") or ""), str(b.get("new_text") or ""), workspace_path=ws, reason=rsn)
        else:
            r = st.remove(t, str(b.get("old_text") or ""), workspace_path=ws, reason=rsn)
        self._json(200, r)

    def _rollback(self, b: dict[str, Any]) -> None:
        self._json(200, self._ctx()[3].rollback(_int(b.get("revision_id"), "revision_id")))

    def _search(self, qs: dict[str, list[str]]) -> None:
        _, cfg, db, _ = self._ctx()
        q = (qs.get("q") or [""])[0].strip()
        sc = ((qs.get("scope") or ["all"])[0] or "all").strip().lower()
        sc = sc if sc in ("all", "vault", "sessions") else "all"
        md = ((qs.get("mode") or ["hybrid"])[0] or "hybrid").strip().lower()
        md = md if md in ("hybrid", "fts", "semantic") else "hybrid"
        ws, lim = _ws((qs.get("workspace") or [""])[0]), max(1, min(50, _int((qs.get("limit") or ["15"])[0], "limit", 15)))
        v = db.vault_search(q, workspace_path=ws or None, limit=lim, search_mode=md) if sc in ("all", "vault") else []
        s = db.session_search(q, workspace_path=ws or None, limit=lim, search_mode=md) if (sc in ("all", "sessions") and q) else []
        used = next((x["search_mode_used"] for a in (v, s) for x in a if x.get("search_mode_used")), "")
        used = used or ("fts" if (md == "fts" or not cfg.semantic.is_enabled() or not q) else md)
        self._json(200, {"ok": True, "query": q, "scope": sc, "mode": md, "search_mode_used": used, "vault": v, "sessions": s})

    def _sess(self, qs: dict[str, list[str]]) -> None:
        cid = (qs.get("id") or [""])[0].strip()
        if not cid:
            raise _Err(400, "invalid_args", "Missing 'id'.")
        self._json(200, self._ctx()[2].session_get(cid, max_turns=max(1, min(100, _int((qs.get("max_turns") or ["40"])[0], "max_turns", 40)))))

    def _vsave(self, b: dict[str, Any]) -> None:
        try:
            conf = float(b.get("confidence", 1.0))
        except (TypeError, ValueError):
            conf = 1.0
        self._json(200, self._ctx()[2].vault_save(str(b.get("title") or ""), str(b.get("content") or ""), tags=_tags(b.get("tags")), workspace_path=_ws(b.get("workspace_path")), confidence=conf))

    def _vdel(self, b: dict[str, Any]) -> None:
        self._json(200, self._ctx()[2].vault_delete(_int(b.get("note_id") if b.get("note_id") is not None else b.get("id"), "note_id")))

    def _rmark(self, b: dict[str, Any]) -> None:
        self._json(200, self._ctx()[2].review_queue_mark(str(b.get("conversation_id") or ""), status=str(b.get("status") or "reviewed"), summary=str(b.get("summary") or "")))

    def _vget(self, _qs: dict[str, list[str]]) -> None:
        _, cfg, db, _ = self._ctx()
        self._json(200, {"ok": True, "semantic": public_semantic_dict(cfg), "vector": db.get_vector_stats(cfg)})

    def _vset(self, b: dict[str, Any]) -> None:
        d, _, db, _ = self._ctx()
        try:
            cfg = save_config({"semantic": b.get("semantic") if isinstance(b.get("semantic"), dict) else b}, data_dir=d)
        except ValueError as e:
            return self._json(200, {"ok": False, "error": "INVALID_CONFIG", "message": str(e)})
        self._json(200, {"ok": True, "semantic": public_semantic_dict(cfg), "vector": db.get_vector_stats(cfg)})

    def _vtest(self, b: dict[str, Any]) -> None:
        _, cfg, _, _ = self._ctx()
        ov = b.get("semantic") if isinstance(b.get("semantic"), dict) else b
        if ov:
            for k in ("mode", "model", "base_url", "api_key_env", "dim", "timeout_sec"):
                if k in ov and ov[k] is not None:
                    setattr(cfg.semantic, k, ov[k])
            rk = ov.get("api_key")
            if isinstance(rk, str) and rk.strip() and rk.strip() != "***":
                cfg.semantic.api_key = rk.strip()
        self._json(200, SemanticEngine(cfg).test_connection())

    def _vreidx(self, b: dict[str, Any]) -> None:
        _, cfg, db, _ = self._ctx()
        sc = str(b.get("scope") or "all").strip().lower()
        r = db.semantic_reindex(scope=sc if sc in ("all", "vault", "sessions") else "all", limit=max(1, min(2000, _int(b.get("limit"), "limit", 200))), force=bool(b.get("force", False)), cfg=cfg)
        r["vector"] = db.get_vector_stats(cfg)
        self._json(200, r)

    def _arget(self, _qs: dict[str, list[str]]) -> None:
        _, cfg, db, _ = self._ctx()
        self._json(200, {
            "ok": True,
            "auto_review": public_auto_review_dict(cfg),
            "runs": db.list_auto_review_runs(limit=10),
        })

    def _arset(self, b: dict[str, Any]) -> None:
        d, _, db, _ = self._ctx()
        src = b.get("auto_review") if isinstance(b.get("auto_review"), dict) else b
        payload = dict(src)
        if "min_new_turns" in payload and payload["min_new_turns"] is not None:
            payload["min_new_turns"] = _parse_limit(payload["min_new_turns"], "min_new_turns", 1, 50)
        if "cooldown_sec" in payload and payload["cooldown_sec"] is not None:
            payload["cooldown_sec"] = _parse_limit(payload["cooldown_sec"], "cooldown_sec", 0, 86400)
        if "max_messages" in payload and payload["max_messages"] is not None:
            payload["max_messages"] = _parse_limit(payload["max_messages"], "max_messages", 2, 100)
        if "api_key" in payload and payload["api_key"] is None:
            payload.pop("api_key", None)
        try:
            cfg = save_config({"auto_review": payload}, data_dir=d)
        except ValueError as e:
            return self._json(400, {"ok": False, "error": "INVALID_CONFIG", "message": str(e)})
        self._json(200, {
            "ok": True,
            "auto_review": public_auto_review_dict(cfg),
            "runs": db.list_auto_review_runs(limit=10),
        })

    def _arrun(self, b: dict[str, Any]) -> None:
        d, _, _, _ = self._ctx()
        cid = str(b.get("conversation_id") or "").strip() or None
        ws = _ws(b.get("workspace_path") or b.get("workspace"))
        dry = bool(b.get("dry_run", False))
        force = bool(b.get("force", True))
        res = run_auto_review(conversation_id=cid, workspace_path=ws, data_dir=d, dry_run=dry, force=force)
        ok = bool(res.get("ok", True)) if isinstance(res, dict) else True
        self._json(200, {"ok": ok, "result": res})

    def _cresolve(self, b: dict[str, Any]) -> None:
        _, _, db, st = self._ctx()
        cid = _int(b.get("candidate_id") if b.get("candidate_id") is not None else b.get("id"), "candidate_id")
        action = str(b.get("action") or "").strip().lower()
        if action not in ("accept", "dismiss"):
            raise _Err(400, "invalid_args", "Action must be 'accept' or 'dismiss'.")
        res = db.candidate_resolve(cid, action=action, store=st)
        if not isinstance(res, dict):
            res = {"ok": bool(res)}
        self._json(200, res)


def create_server(port: int | None = None, token: str | None = None, data_dir: Path | None = None) -> PanelServer:
    p = int(port) if port is not None else int(os.environ.get("ANTIGRAVITY_SIDECAR_WEB_PORT") or os.environ.get("HAGEMI_PANEL_PORT") or os.environ.get("HERMES_PANEL_PORT") or 0)
    t = token if token is not None else os.environ.get("ANTIGRAVITY_SIDECAR_UI_TOKEN", "")
    return PanelServer(("127.0.0.1", p), auth_token=t, data_dir=data_dir)


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            try:
                s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    try:
        os.chdir(str(get_data_dir()))
    except OSError:
        pass
    srv = create_server()
    print(f"listening on http://127.0.0.1:{srv.server_address[1]}", file=sys.stderr, flush=True)
    stop = lambda *_a: threading.Thread(target=srv.shutdown, daemon=True).start()
    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                signal.signal(sig, stop)
            except (OSError, ValueError):
                pass
    try:
        srv.serve_forever(poll_interval=0.25)
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
