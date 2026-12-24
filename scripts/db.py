"""SQLite WAL + FTS5 storage engine for sessions, vault, revisions, skills, review queue, and auto-review."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

try:
    from .cjk import build_fts_query, extract_highlight_terms, tokenize_for_fts
    from .config import (
        MemoryConfig,
        get_data_dir,
        load_config,
        parse_iso_utc,
        public_auto_review_dict,
        utc_now_iso,
        workspace_id,
    )
    from .security import scan_content
    from .semantic import (
        SemanticEngine,
        SemanticError,
        content_hash,
        cosine_similarity,
        pack_vector,
        rrf_fuse,
        unpack_vector,
    )
except ImportError:  # pragma: no cover - direct script execution fallback
    from cjk import build_fts_query, extract_highlight_terms, tokenize_for_fts
    from config import (
        MemoryConfig,
        get_data_dir,
        load_config,
        parse_iso_utc,
        public_auto_review_dict,
        utc_now_iso,
        workspace_id,
    )
    from security import scan_content
    from semantic import (
        SemanticEngine,
        SemanticError,
        content_hash,
        cosine_similarity,
        pack_vector,
        rrf_fuse,
        unpack_vector,
    )

ITEM_TYPE_VAULT = "vault"
ITEM_TYPE_SESSION_MESSAGE = "session_message"
VALID_CANDIDATE_TARGETS = ("user", "memory", "project", "vault")

_ADDITIONAL_METADATA_RE = re.compile(
    r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>",
    re.DOTALL | re.IGNORECASE,
)
_USER_SETTINGS_RE = re.compile(
    r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>",
    re.DOTALL | re.IGNORECASE,
)
_USER_REQUEST_RE = re.compile(
    r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>",
    re.DOTALL | re.IGNORECASE,
)
_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
_FM_NAME_RE = re.compile(r"(?m)^name\s*:\s*(.+?)\s*$")
_FM_DESC_RE = re.compile(r"(?m)^description\s*:\s*(.+?)\s*$")


def _norm_dedup_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def default_skill_roots() -> list[Path]:
    """Return default skill directories: global skills + all installed plugin skills."""
    config_root = Path.home() / ".gemini" / "config"
    roots: list[Path] = [config_root / "skills"]
    plugins_dir = config_root / "plugins"
    if plugins_dir.is_dir():
        try:
            for plugin_dir in sorted(plugins_dir.iterdir(), key=lambda p: p.name.lower()):
                if not plugin_dir.is_dir() or plugin_dir.name.startswith("."):
                    continue
                plugin_skills = plugin_dir / "skills"
                if plugin_skills.is_dir():
                    roots.append(plugin_skills)
        except OSError:
            pass
    return roots


def _clean_user_input(raw_content: Any) -> str:
    """Strip AGY metadata/settings wrappers and keep clean <USER_REQUEST> text."""
    if raw_content is None:
        return ""
    text = raw_content if isinstance(raw_content, str) else json.dumps(raw_content, ensure_ascii=False)
    text = _ADDITIONAL_METADATA_RE.sub("", text)
    text = _USER_SETTINGS_RE.sub("", text)
    req_matches = _USER_REQUEST_RE.findall(text)
    if req_matches:
        cleaned = "\n\n".join(m.strip() for m in req_matches if m.strip())
    else:
        cleaned = text.strip()
    return cleaned.strip()


def _extract_planner_text(step: dict[str, Any]) -> str:
    """Extract assistant response text from an AGY PLANNER_RESPONSE step."""
    for key in ("content", "response", "text"):
        val = step.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_tool_names(step: dict[str, Any]) -> list[str]:
    """Extract deduplicated tool call names from a PLANNER_RESPONSE step."""
    raw_calls = step.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for tc in raw_calls:
        if isinstance(tc, dict):
            name = str(tc.get("name") or "").strip()
        elif isinstance(tc, str):
            name = tc.strip()
        else:
            name = ""
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _make_snippet(content: str, query: str, max_len: int = 240) -> str:
    """Build a clean contextual snippet centered around the earliest match."""
    collapsed = re.sub(r"\s+", " ", (content or "")).strip()
    if len(collapsed) <= max_len:
        return collapsed

    terms = extract_highlight_terms(query)
    lower_text = collapsed.lower()
    hit_pos = -1
    for term in terms:
        idx = lower_text.find(term.lower())
        if idx != -1:
            hit_pos = idx
            break

    if hit_pos == -1:
        return collapsed[: max_len - 1].rstrip() + "…"

    half = max_len // 2
    start = max(0, hit_pos - half // 2)
    end = min(len(collapsed), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)

    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(collapsed) else ""
    return prefix + collapsed[start:end].strip() + suffix


def _recency_multiplier(ts: str | None, now: datetime) -> float:
    """Smooth recency decay multiplier in (0.5, 1.0]."""
    dt = parse_iso_utc(ts)
    if dt is None:
        return 0.75
    age_days = max(0.0, (now - dt).total_seconds() / 86400.0)
    return 0.5 + 0.5 * math.exp(-age_days / 30.0)


def _vault_embed_text(title: str, content: str, tags: list[str] | None = None) -> str:
    """Compose canonical document text for Vault note embedding."""
    parts = [(title or "").strip(), (content or "").strip()]
    if tags:
        tag_str = " ".join(str(t).strip() for t in tags if str(t).strip())
        if tag_str:
            parts.append(tag_str)
    return "\n".join(p for p in parts if p)


def _session_message_embed_text(
    role: str,
    content: str,
    tool_names: str = "",
    preceding_user: str = "",
) -> str:
    """Compose canonical document text for a session message row (user/assistant turn)."""
    parts: list[str] = []
    norm_role = (role or "").strip().lower()
    clean_content = (content or "").strip()
    clean_prev = (preceding_user or "").strip()

    if norm_role == "assistant" and clean_prev:
        parts.append(f"user: {clean_prev}")
    if clean_content:
        parts.append(f"{norm_role}: {clean_content}" if norm_role else clean_content)
    clean_tools = (tool_names or "").replace(",", " ").strip()
    if clean_tools:
        parts.append(f"tools: {clean_tools}")
    return "\n".join(parts)


def _parse_skill_frontmatter(skill_md: Path) -> tuple[str, str]:
    """Extract (name, description) from a SKILL.md YAML frontmatter block."""
    fallback_name = skill_md.parent.name
    try:
        raw = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return fallback_name, ""

    m = _FRONTMATTER_RE.match(raw)
    if not m:
        return fallback_name, ""
    fm = m.group(1)

    name_m = _FM_NAME_RE.search(fm)
    name = name_m.group(1).strip().strip("\"'") if name_m else fallback_name
    if not name:
        name = fallback_name

    desc = ""
    desc_m = _FM_DESC_RE.search(fm)
    if desc_m:
        first_line = desc_m.group(1).strip()
        if first_line in (">", ">-", "|", "|-"):
            lines = fm[desc_m.end() :].splitlines()
            collected: list[str] = []
            for line in lines:
                if line.startswith((" ", "\t")):
                    collected.append(line.strip())
                elif line.strip() == "":
                    if collected:
                        break
                else:
                    break
            desc = " ".join(collected).strip()
        else:
            desc = first_line.strip("\"'")
    return name, desc


class MemoryDB:
    """SQLite WAL + FTS5 database backing Hagemi Memory."""

    def __init__(self, data_dir: Path | str | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "state.db"
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def close(self) -> None:
        """Explicit no-op close hook (connections are closed per operation)."""

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    conversation_id TEXT PRIMARY KEY,
                    workspace_path  TEXT NOT NULL DEFAULT '',
                    workspace_id    TEXT NOT NULL DEFAULT '',
                    model_name      TEXT NOT NULL DEFAULT '',
                    transcript_path TEXT NOT NULL DEFAULT '',
                    byte_offset     INTEGER NOT NULL DEFAULT 0,
                    turn_count      INTEGER NOT NULL DEFAULT 0,
                    first_seen_at   TEXT NOT NULL,
                    updated_at      TEXT NOT NULL,
                    summary         TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_sessions_ws_updated
                    ON sessions(workspace_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS messages (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    step_index      INTEGER NOT NULL,
                    role            TEXT NOT NULL,
                    content         TEXT NOT NULL,
                    tool_names      TEXT NOT NULL DEFAULT '',
                    created_at      TEXT NOT NULL,
                    UNIQUE(conversation_id, step_index)
                );

                CREATE INDEX IF NOT EXISTS idx_messages_conv_step
                    ON messages(conversation_id, step_index);

                CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                    tokenized,
                    content,
                    conversation_id UNINDEXED,
                    workspace_id UNINDEXED,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS vault (
                    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
                    title                  TEXT NOT NULL,
                    content                TEXT NOT NULL,
                    tags_json              TEXT NOT NULL DEFAULT '[]',
                    workspace_id           TEXT NOT NULL DEFAULT '',
                    workspace_path         TEXT NOT NULL DEFAULT '',
                    source_conversation_id TEXT NOT NULL DEFAULT '',
                    confidence             REAL NOT NULL DEFAULT 1.0,
                    created_at             TEXT NOT NULL,
                    updated_at             TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_vault_ws_updated
                    ON vault(workspace_id, updated_at DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts USING fts5(
                    tokenized_title,
                    tokenized_content,
                    tokenized_tags,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS memory_revisions (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    target          TEXT NOT NULL,
                    workspace_id    TEXT NOT NULL DEFAULT '',
                    old_content     TEXT NOT NULL,
                    new_content     TEXT NOT NULL,
                    conversation_id TEXT NOT NULL DEFAULT '',
                    reason          TEXT NOT NULL DEFAULT '',
                    created_at      TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_revisions_target_ws
                    ON memory_revisions(target, workspace_id, id DESC);

                CREATE TABLE IF NOT EXISTS skill_usage (
                    skill_name    TEXT PRIMARY KEY,
                    skill_path    TEXT NOT NULL DEFAULT '',
                    use_count     INTEGER NOT NULL DEFAULT 0,
                    first_used_at TEXT NOT NULL,
                    last_used_at  TEXT NOT NULL,
                    source        TEXT NOT NULL DEFAULT 'hook'
                );

                CREATE TABLE IF NOT EXISTS review_queue (
                    conversation_id TEXT PRIMARY KEY,
                    workspace_path  TEXT NOT NULL DEFAULT '',
                    status          TEXT NOT NULL DEFAULT 'pending',
                    new_turns       INTEGER NOT NULL DEFAULT 0,
                    queued_at       TEXT NOT NULL,
                    reviewed_at     TEXT NOT NULL DEFAULT '',
                    summary         TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_review_queue_status
                    ON review_queue(status, queued_at DESC);

                CREATE TABLE IF NOT EXISTS embeddings (
                    item_type    TEXT NOT NULL,
                    item_id      TEXT NOT NULL,
                    model_key    TEXT NOT NULL,
                    dim          INTEGER NOT NULL,
                    norm         REAL NOT NULL,
                    vec          BLOB NOT NULL,
                    content_hash TEXT NOT NULL,
                    updated_at   TEXT NOT NULL,
                    PRIMARY KEY (item_type, item_id, model_key)
                );

                CREATE INDEX IF NOT EXISTS idx_embeddings_type_model
                    ON embeddings(item_type, model_key);

                CREATE TABLE IF NOT EXISTS review_candidates (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL DEFAULT '',
                    workspace_path  TEXT NOT NULL DEFAULT '',
                    target          TEXT NOT NULL,
                    title           TEXT NOT NULL DEFAULT '',
                    content         TEXT NOT NULL,
                    tags_json       TEXT NOT NULL DEFAULT '[]',
                    confidence      REAL NOT NULL DEFAULT 0.8,
                    source_mode     TEXT NOT NULL DEFAULT 'heuristic',
                    status          TEXT NOT NULL DEFAULT 'pending',
                    reason          TEXT NOT NULL DEFAULT '',
                    created_at      TEXT NOT NULL,
                    resolved_at     TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_review_candidates_status
                    ON review_candidates(status, created_at DESC);

                CREATE TABLE IF NOT EXISTS auto_review_runs (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL DEFAULT '',
                    workspace_path  TEXT NOT NULL DEFAULT '',
                    mode            TEXT NOT NULL DEFAULT '',
                    status          TEXT NOT NULL DEFAULT 'ok',
                    extracted_count INTEGER NOT NULL DEFAULT 0,
                    applied_count   INTEGER NOT NULL DEFAULT 0,
                    candidate_count INTEGER NOT NULL DEFAULT 0,
                    summary         TEXT NOT NULL DEFAULT '',
                    error           TEXT NOT NULL DEFAULT '',
                    duration_ms     REAL NOT NULL DEFAULT 0.0,
                    created_at      TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_auto_review_runs_conv
                    ON auto_review_runs(conversation_id, created_at DESC);
                """
            )

    def _load_config(self, cfg: MemoryConfig | None = None) -> MemoryConfig:
        return cfg if cfg is not None else load_config(self.data_dir)

    # ------------------------------------------------------------------
    # Optional Semantic Vector Storage & Search
    # ------------------------------------------------------------------
    def _has_vectors(self, item_type: str, model_key: str) -> bool:
        if not item_type or not model_key:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM embeddings WHERE item_type = ? AND model_key = ? LIMIT 1",
                (item_type, model_key),
            ).fetchone()
        return row is not None

    def upsert_embedding(
        self,
        item_type: str,
        item_id: str | int,
        text: str,
        engine: SemanticEngine,
        *,
        force: bool = False,
        timeout_override: float | None = None,
    ) -> bool:
        """Compute and upsert an embedding vector, skipping recompute if content_hash matches."""
        if not engine.is_enabled():
            return False
        itype = str(item_type or "").strip()
        iid = str(item_id or "").strip()
        mkey = engine.model_key()
        clean_text = (text or "").strip()
        if not itype or not iid or not mkey or not clean_text:
            return False

        chash = content_hash(clean_text)
        if not force:
            with self._connect() as conn:
                existing = conn.execute(
                    """
                    SELECT content_hash FROM embeddings
                    WHERE item_type = ? AND item_id = ? AND model_key = ?
                    """,
                    (itype, iid, mkey),
                ).fetchone()
            if existing is not None and existing["content_hash"] == chash:
                return False

        vec = engine.embed_text(
            clean_text,
            task_type="RETRIEVAL_DOCUMENT",
            timeout_override=timeout_override,
        )
        blob, dim, norm = pack_vector(vec)
        if dim <= 0 or norm <= 0.0:
            return False

        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO embeddings
                    (item_type, item_id, model_key, dim, norm, vec, content_hash, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_type, item_id, model_key) DO UPDATE SET
                    dim          = excluded.dim,
                    norm         = excluded.norm,
                    vec          = excluded.vec,
                    content_hash = excluded.content_hash,
                    updated_at   = excluded.updated_at
                """,
                (itype, iid, mkey, dim, norm, sqlite3.Binary(blob), chash, now),
            )
        return True

    def delete_embedding(self, item_type: str, item_id: str | int) -> int:
        """Delete all stored embeddings for (item_type, item_id) across all models."""
        itype = str(item_type or "").strip()
        iid = str(item_id or "").strip()
        if not itype or not iid:
            return 0
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM embeddings WHERE item_type = ? AND item_id = ?",
                (itype, iid),
            )
            return int(cur.rowcount)

    def vector_search(
        self,
        item_type: str,
        query: str,
        engine: SemanticEngine,
        *,
        limit: int = 20,
        min_similarity: float | None = None,
    ) -> list[dict[str, Any]]:
        """Run exact cosine similarity search filtered strictly by engine.model_key()."""
        if not engine.is_enabled():
            return []
        clean_query = (query or "").strip()
        itype = str(item_type or "").strip()
        mkey = engine.model_key()
        if not clean_query or not itype or not mkey:
            return []

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT item_id, dim, norm, vec
                FROM embeddings
                WHERE item_type = ? AND model_key = ?
                """,
                (itype, mkey),
            ).fetchall()

        if not rows:
            return []

        q_vec = engine.embed_query(clean_query)
        q_blob, q_dim, q_norm = pack_vector(q_vec)
        if q_dim <= 0 or q_norm <= 0.0:
            return []
        q_arr = unpack_vector(q_blob)

        threshold = (
            float(engine.semantic.min_similarity)
            if min_similarity is None
            else float(min_similarity)
        )
        lim = max(1, min(int(limit), 500))

        scored: list[dict[str, Any]] = []
        for r in rows:
            if int(r["dim"]) != q_dim:
                continue
            doc_arr = unpack_vector(r["vec"])
            sim = cosine_similarity(q_arr, doc_arr, norm_a=q_norm, norm_b=float(r["norm"]))
            if sim >= threshold:
                scored.append(
                    {
                        "item_id": r["item_id"],
                        "similarity": round(float(sim), 6),
                    }
                )

        scored.sort(key=lambda x: (-x["similarity"], x["item_id"]))
        return scored[:lim]

    def get_vector_stats(self, cfg: MemoryConfig | None = None) -> dict[str, Any]:
        """Return vector layer status and indexed coverage counts for the active model."""
        active_cfg = self._load_config(cfg)
        sem = active_cfg.semantic
        mkey = sem.model_key()
        with self._connect() as conn:
            vault_total = int(conn.execute("SELECT COUNT(*) FROM vault").fetchone()[0])
            session_messages_total = int(
                conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            )
            if mkey:
                vault_vectors = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM embeddings WHERE item_type = ? AND model_key = ?",
                        (ITEM_TYPE_VAULT, mkey),
                    ).fetchone()[0]
                )
                session_vectors = int(
                    conn.execute(
                        """
                        SELECT COUNT(*) FROM embeddings
                        WHERE item_type IN (?, 'message', 'session') AND model_key = ?
                        """,
                        (ITEM_TYPE_SESSION_MESSAGE, mkey),
                    ).fetchone()[0]
                )
            else:
                vault_vectors = 0
                session_vectors = 0

        return {
            "mode": sem.mode,
            "enabled": sem.is_enabled(),
            "model_key": mkey,
            "effective_model": sem.effective_model(),
            "vault_vectors": vault_vectors,
            "session_vectors": session_vectors,
            "total_vectors": vault_vectors + session_vectors,
            "vault_total": vault_total,
            "session_messages_total": session_messages_total,
        }

    def semantic_reindex(
        self,
        scope: str = "all",
        limit: int = 200,
        force: bool = False,
        cfg: MemoryConfig | None = None,
    ) -> dict[str, Any]:
        """Batch-embed Vault notes and/or session messages for the active semantic provider."""
        norm_scope = (scope or "all").strip().lower()
        if norm_scope not in ("all", "vault", "sessions"):
            return {
                "ok": False,
                "error": "INVALID_SCOPE",
                "message": f"Invalid scope {scope!r}; expected 'all', 'vault', or 'sessions'.",
                "mode": "",
                "model_key": "",
                "embedded": 0,
                "skipped": 0,
                "errors": 0,
                "total_vectors": 0,
            }

        active_cfg = self._load_config(cfg)
        engine = SemanticEngine(active_cfg)
        if not engine.is_enabled():
            stats = self.get_vector_stats(active_cfg)
            return {
                "ok": False,
                "error": "SEMANTIC_DISABLED",
                "message": "Semantic vector layer is disabled (mode='off'). Configure a provider first.",
                "mode": active_cfg.semantic.mode,
                "model_key": "",
                "scope": norm_scope,
                "embedded": 0,
                "skipped": 0,
                "errors": 0,
                "total_vectors": stats["total_vectors"],
            }

        lim = max(1, min(int(limit), 5000))
        embedded = 0
        skipped = 0
        errors = 0
        error_samples: list[str] = []
        consecutive_errors = 0
        processed = 0
        aborted_early = False

        if norm_scope in ("all", "vault"):
            with self._connect() as conn:
                v_rows = conn.execute(
                    """
                    SELECT id, title, content, tags_json
                    FROM vault
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()

            for r in v_rows:
                if processed >= lim:
                    break
                processed += 1
                try:
                    tags = json.loads(r["tags_json"] or "[]")
                except json.JSONDecodeError:
                    tags = []
                doc_text = _vault_embed_text(r["title"], r["content"], tags)
                if not doc_text:
                    skipped += 1
                    continue
                try:
                    did_embed = self.upsert_embedding(
                        ITEM_TYPE_VAULT,
                        str(r["id"]),
                        doc_text,
                        engine,
                        force=force,
                    )
                    if did_embed:
                        embedded += 1
                    else:
                        skipped += 1
                    consecutive_errors = 0
                except (SemanticError, Exception) as exc:
                    errors += 1
                    consecutive_errors += 1
                    if len(error_samples) < 3:
                        error_samples.append(str(exc))
                    if consecutive_errors >= 3:
                        aborted_early = True
                        break

        if not aborted_early and norm_scope in ("all", "sessions") and processed < lim:
            remaining = lim - processed
            with self._connect() as conn:
                m_rows = conn.execute(
                    """
                    SELECT id, conversation_id, step_index, role, content, tool_names
                    FROM messages
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (remaining,),
                ).fetchall()

                prev_user_map: dict[int, str] = {}
                for r in m_rows:
                    if str(r["role"] or "").lower() == "assistant":
                        prev_row = conn.execute(
                            """
                            SELECT content FROM messages
                            WHERE conversation_id = ? AND role = 'user' AND step_index < ?
                            ORDER BY step_index DESC, id DESC
                            LIMIT 1
                            """,
                            (r["conversation_id"], r["step_index"]),
                        ).fetchone()
                        if prev_row is not None and prev_row["content"]:
                            prev_user_map[int(r["id"])] = str(prev_row["content"])

            for r in m_rows:
                processed += 1
                doc_text = _session_message_embed_text(
                    r["role"],
                    r["content"],
                    r["tool_names"],
                    preceding_user=prev_user_map.get(int(r["id"]), ""),
                )
                if not doc_text:
                    skipped += 1
                    continue
                try:
                    did_embed = self.upsert_embedding(
                        ITEM_TYPE_SESSION_MESSAGE,
                        str(r["id"]),
                        doc_text,
                        engine,
                        force=force,
                    )
                    if did_embed:
                        embedded += 1
                    else:
                        skipped += 1
                    consecutive_errors = 0
                except (SemanticError, Exception) as exc:
                    errors += 1
                    consecutive_errors += 1
                    if len(error_samples) < 3:
                        error_samples.append(str(exc))
                    if consecutive_errors >= 3:
                        aborted_early = True
                        break

        stats = self.get_vector_stats(active_cfg)
        ok = (errors == 0) or (embedded > 0) or (skipped > 0)
        result: dict[str, Any] = {
            "ok": ok,
            "mode": active_cfg.semantic.mode,
            "model_key": engine.model_key(),
            "scope": norm_scope,
            "embedded": embedded,
            "skipped": skipped,
            "errors": errors,
            "total_vectors": stats["total_vectors"],
            "vault_vectors": stats["vault_vectors"],
            "session_vectors": stats["session_vectors"],
        }
        if error_samples:
            result["error_samples"] = error_samples
        if aborted_early:
            result["aborted_early"] = True
        return result

    def list_workspaces(self) -> list[dict[str, Any]]:
        """List known workspaces from sessions, vault, and <data_dir>/projects/."""
        ws_map: dict[str, dict[str, Any]] = {}

        def _merge(
            ws_id: str,
            ws_path: str = "",
            session_count: int = 0,
            vault_count: int = 0,
            last_seen: str = "",
        ) -> None:
            key = (ws_id or "").strip()
            if not key:
                return
            entry = ws_map.get(key)
            if entry is None:
                ws_map[key] = {
                    "workspace_id": key,
                    "workspace_path": (ws_path or "").strip(),
                    "session_count": int(session_count),
                    "vault_count": int(vault_count),
                    "last_seen": (last_seen or "").strip(),
                }
            else:
                if not entry["workspace_path"] and (ws_path or "").strip():
                    entry["workspace_path"] = ws_path.strip()
                entry["session_count"] += int(session_count)
                entry["vault_count"] += int(vault_count)
                if (last_seen or "").strip() > entry["last_seen"]:
                    entry["last_seen"] = last_seen.strip()

        with self._connect() as conn:
            sess_rows = conn.execute(
                """
                SELECT
                    workspace_id,
                    MAX(workspace_path) AS workspace_path,
                    COUNT(*) AS session_count,
                    MAX(updated_at) AS last_seen
                FROM sessions
                WHERE workspace_id != ''
                GROUP BY workspace_id
                """
            ).fetchall()
            for r in sess_rows:
                _merge(
                    r["workspace_id"],
                    ws_path=r["workspace_path"],
                    session_count=int(r["session_count"]),
                    last_seen=r["last_seen"],
                )

            vault_rows = conn.execute(
                """
                SELECT
                    workspace_id,
                    MAX(workspace_path) AS workspace_path,
                    COUNT(*) AS vault_count,
                    MAX(updated_at) AS last_seen
                FROM vault
                WHERE workspace_id != ''
                GROUP BY workspace_id
                """
            ).fetchall()
            for r in vault_rows:
                _merge(
                    r["workspace_id"],
                    ws_path=r["workspace_path"],
                    vault_count=int(r["vault_count"]),
                    last_seen=r["last_seen"],
                )

        projects_dir = self.data_dir / "projects"
        if projects_dir.is_dir():
            try:
                for child in sorted(projects_dir.iterdir(), key=lambda p: p.name.lower()):
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    mem_file = child / "MEMORY.md"
                    mtime_iso = ""
                    if mem_file.is_file():
                        try:
                            mtime_iso = datetime.fromtimestamp(
                                mem_file.stat().st_mtime, tz=timezone.utc
                            ).strftime("%Y-%m-%dT%H:%M:%SZ")
                        except OSError:
                            mtime_iso = ""
                    _merge(child.name, last_seen=mtime_iso)
            except OSError:
                pass

        items = list(ws_map.values())
        items.sort(key=lambda x: (x["last_seen"], x["workspace_id"]), reverse=True)
        return items

    # ------------------------------------------------------------------
    # Memory revision history
    # ------------------------------------------------------------------
    def record_revision(
        self,
        target: str,
        workspace_id: str,
        old_content: str,
        new_content: str,
        conversation_id: str = "",
        reason: str = "",
    ) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO memory_revisions
                    (target, workspace_id, old_content, new_content, conversation_id, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target,
                    workspace_id or "",
                    old_content,
                    new_content,
                    conversation_id or "",
                    reason or "",
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_revisions(
        self,
        target: str | None = None,
        workspace_id: str = "",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if target:
            clauses.append("target = ?")
            params.append(target)
        if workspace_id:
            clauses.append("workspace_id = ?")
            params.append(workspace_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(int(limit), 200))
        params.append(lim)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, target, workspace_id, old_content, new_content,
                       conversation_id, reason, created_at
                FROM memory_revisions
                {where}
                ORDER BY id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_revision(self, revision_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, target, workspace_id, old_content, new_content,
                       conversation_id, reason, created_at
                FROM memory_revisions
                WHERE id = ?
                """,
                (int(revision_id),),
            ).fetchone()
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------
    # Incremental AGY transcript indexing & session search
    # ------------------------------------------------------------------
    def index_transcript(
        self,
        conversation_id: str,
        transcript_path: str,
        workspace_path: str = "",
        model_name: str = "",
    ) -> dict[str, Any]:
        conv_id = (conversation_id or "").strip()
        if not conv_id or not transcript_path:
            return {
                "ok": False,
                "error": "INVALID_ARGS",
                "indexed_messages": 0,
                "new_turns": 0,
                "byte_offset": 0,
                "delta_bytes": 0,
            }

        path = Path(transcript_path)
        if not path.is_file():
            return {
                "ok": False,
                "error": "TRANSCRIPT_NOT_FOUND",
                "conversation_id": conv_id,
                "transcript_path": str(path),
                "indexed_messages": 0,
                "new_turns": 0,
                "byte_offset": 0,
                "delta_bytes": 0,
            }

        ws_path = (workspace_path or "").strip()
        ws_id = workspace_id(ws_path) if ws_path else ""
        now = utc_now_iso()

        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT workspace_path, workspace_id, model_name, byte_offset,
                       turn_count, first_seen_at, summary
                FROM sessions
                WHERE conversation_id = ?
                """,
                (conv_id,),
            ).fetchone()

            prev_offset = int(existing["byte_offset"]) if existing else 0
            prev_turns = int(existing["turn_count"]) if existing else 0
            first_seen = existing["first_seen_at"] if existing else now
            summary = existing["summary"] if existing else ""
            if not ws_path and existing:
                ws_path = existing["workspace_path"]
                ws_id = existing["workspace_id"]
            if not model_name and existing:
                model_name = existing["model_name"]

            file_size = path.stat().st_size
            if file_size < prev_offset:
                prev_offset = 0

            if file_size == prev_offset and existing is not None:
                return {
                    "ok": True,
                    "conversation_id": conv_id,
                    "indexed_messages": 0,
                    "new_turns": 0,
                    "turn_count": prev_turns,
                    "byte_offset": prev_offset,
                    "delta_bytes": 0,
                }

            parsed_records: list[tuple[int, str, str, str, str]] = []
            new_turns = 0
            new_offset = prev_offset
            fallback_step = 0

            with path.open("rb") as f:
                f.seek(prev_offset)
                while True:
                    raw_line = f.readline()
                    if not raw_line:
                        break
                    line_end = f.tell()
                    stripped = raw_line.strip()
                    if not stripped:
                        new_offset = line_end
                        continue

                    try:
                        obj = json.loads(stripped.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        if not raw_line.endswith(b"\n"):
                            break
                        new_offset = line_end
                        continue

                    new_offset = line_end
                    if not isinstance(obj, dict):
                        continue

                    step_type = str(obj.get("type") or "").upper()
                    raw_idx = obj.get("step_index")
                    if isinstance(raw_idx, int):
                        step_index = raw_idx
                    else:
                        step_index = fallback_step
                    fallback_step = max(fallback_step + 1, step_index + 1)
                    created_at = str(obj.get("created_at") or now)

                    if step_type == "USER_INPUT":
                        cleaned = _clean_user_input(obj.get("content", ""))
                        if cleaned:
                            parsed_records.append(
                                (step_index, "user", cleaned, "", created_at)
                            )
                            new_turns += 1
                            if not summary:
                                summary = re.sub(r"\s+", " ", cleaned)[:140]
                    elif step_type == "PLANNER_RESPONSE":
                        if not model_name and isinstance(obj.get("model"), str):
                            model_name = obj["model"].strip()
                        reply_text = _extract_planner_text(obj)
                        tools = _extract_tool_names(obj)
                        tool_str = ",".join(tools)
                        if reply_text or tool_str:
                            parsed_records.append(
                                (step_index, "assistant", reply_text, tool_str, created_at)
                            )

            indexed_messages = 0
            for step_index, role, content, tool_str, created_at in parsed_records:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO messages
                        (conversation_id, step_index, role, content, tool_names, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (conv_id, step_index, role, content, tool_str, created_at),
                )
                if cur.rowcount > 0:
                    msg_id = int(cur.lastrowid)
                    fts_source = f"{content} {tool_str.replace(',', ' ')}".strip()
                    tokenized = tokenize_for_fts(fts_source)
                    conn.execute(
                        """
                        INSERT INTO messages_fts
                            (rowid, tokenized, content, conversation_id, workspace_id)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (msg_id, tokenized, content, conv_id, ws_id),
                    )
                    indexed_messages += 1

            total_turns = prev_turns + new_turns
            conn.execute(
                """
                INSERT INTO sessions
                    (conversation_id, workspace_path, workspace_id, model_name,
                     transcript_path, byte_offset, turn_count, first_seen_at, updated_at, summary)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET
                    workspace_path  = CASE WHEN excluded.workspace_path != '' THEN excluded.workspace_path ELSE sessions.workspace_path END,
                    workspace_id    = CASE WHEN excluded.workspace_id != '' THEN excluded.workspace_id ELSE sessions.workspace_id END,
                    model_name      = CASE WHEN excluded.model_name != '' THEN excluded.model_name ELSE sessions.model_name END,
                    transcript_path = excluded.transcript_path,
                    byte_offset     = excluded.byte_offset,
                    turn_count      = excluded.turn_count,
                    updated_at      = excluded.updated_at,
                    summary         = CASE WHEN sessions.summary = '' THEN excluded.summary ELSE sessions.summary END
                """,
                (
                    conv_id,
                    ws_path,
                    ws_id,
                    model_name or "",
                    str(path),
                    new_offset,
                    total_turns,
                    first_seen,
                    now,
                    summary,
                ),
            )

            if indexed_messages > 0 or new_turns > 0:
                inc_turns = new_turns if new_turns > 0 else 1
                conn.execute(
                    """
                    INSERT INTO review_queue
                        (conversation_id, workspace_path, status, new_turns, queued_at, reviewed_at, summary)
                    VALUES (?, ?, 'pending', ?, ?, '', ?)
                    ON CONFLICT(conversation_id) DO UPDATE SET
                        workspace_path = CASE WHEN excluded.workspace_path != '' THEN excluded.workspace_path ELSE review_queue.workspace_path END,
                        status         = 'pending',
                        new_turns      = CASE
                                            WHEN review_queue.status = 'reviewed' THEN excluded.new_turns
                                            ELSE review_queue.new_turns + excluded.new_turns
                                         END,
                        queued_at      = excluded.queued_at,
                        summary        = CASE WHEN review_queue.summary = '' THEN excluded.summary ELSE review_queue.summary END
                    """,
                    (conv_id, ws_path, inc_turns, now, summary),
                )

        return {
            "ok": True,
            "conversation_id": conv_id,
            "indexed_messages": indexed_messages,
            "new_turns": new_turns,
            "turn_count": total_turns,
            "byte_offset": new_offset,
            "delta_bytes": max(0, new_offset - prev_offset),
        }

    def session_search(
        self,
        query: str,
        workspace_path: str | None = None,
        limit: int = 8,
        days: int | None = None,
        search_mode: str = "hybrid",
    ) -> list[dict[str, Any]]:
        raw_query = (query or "").strip()
        if not raw_query:
            return []

        req_mode = (search_mode or "hybrid").strip().lower()
        if req_mode not in ("hybrid", "fts", "semantic"):
            req_mode = "hybrid"

        lim = max(1, min(int(limit), 50))
        candidate_limit = max(lim * 6, 40)
        target_ws_id = workspace_id(workspace_path) if workspace_path else ""
        now = datetime.now(timezone.utc)
        cutoff: str | None = None
        if days is not None and int(days) > 0:
            cutoff = (now - timedelta(days=int(days))).strftime("%Y-%m-%dT%H:%M:%SZ")

        cfg = self._load_config()
        engine = SemanticEngine(cfg)

        fts_by_conv: dict[str, dict[str, Any]] = {}
        fts_match_counts: dict[str, int] = {}
        fts_ranked: list[tuple[str, float]] = []

        if req_mode in ("fts", "hybrid"):
            fts_query = build_fts_query(raw_query)
            if fts_query:
                params: list[Any] = [fts_query]
                date_filter = ""
                if cutoff is not None:
                    date_filter = "AND m.created_at >= ?"
                    params.append(cutoff)
                params.append(candidate_limit)
                try:
                    with self._connect() as conn:
                        rows = conn.execute(
                            f"""
                            SELECT
                                m.id,
                                m.conversation_id,
                                m.step_index,
                                m.role,
                                m.content,
                                m.tool_names,
                                m.created_at,
                                s.workspace_path,
                                s.workspace_id,
                                s.model_name,
                                s.turn_count,
                                s.updated_at,
                                s.summary,
                                bm25(messages_fts, 1.0, 0.5) AS bm25_rank
                            FROM messages_fts
                            JOIN messages m ON m.id = messages_fts.rowid
                            JOIN sessions s ON s.conversation_id = m.conversation_id
                            WHERE messages_fts MATCH ?
                            {date_filter}
                            ORDER BY bm25_rank ASC
                            LIMIT ?
                            """,
                            params,
                        ).fetchall()
                except sqlite3.OperationalError:
                    rows = []

                for r in rows:
                    conv_id = r["conversation_id"]
                    fts_match_counts[conv_id] = fts_match_counts.get(conv_id, 0) + 1

                    bm25_mag = max(0.01, -float(r["bm25_rank"]))
                    relevance = 1.0 + bm25_mag
                    recency = _recency_multiplier(r["created_at"] or r["updated_at"], now)
                    ws_boost = (
                        1.35
                        if (target_ws_id and r["workspace_id"] == target_ws_id)
                        else 1.0
                    )
                    score = relevance * recency * ws_boost

                    prev = fts_by_conv.get(conv_id)
                    if prev is None or score > prev["score"]:
                        snippet_src = r["content"] or (
                            f"[tools: {r['tool_names']}]" if r["tool_names"] else ""
                        )
                        fts_by_conv[conv_id] = {
                            "conversation_id": conv_id,
                            "workspace_path": r["workspace_path"],
                            "workspace_id": r["workspace_id"],
                            "model_name": r["model_name"],
                            "role": r["role"],
                            "step_index": r["step_index"],
                            "created_at": r["created_at"],
                            "updated_at": r["updated_at"],
                            "turn_count": r["turn_count"],
                            "summary": r["summary"],
                            "snippet": _make_snippet(snippet_src, raw_query),
                            "score": round(score, 4),
                            "matched_messages": 1,
                        }

                fts_items = list(fts_by_conv.values())
                for item in fts_items:
                    item["matched_messages"] = fts_match_counts.get(
                        item["conversation_id"], 1
                    )
                fts_items.sort(key=lambda x: (-x["score"], x["updated_at"]), reverse=False)
                fts_ranked = [(item["conversation_id"], float(item["score"])) for item in fts_items]

        def _finalize_fts() -> list[dict[str, Any]]:
            ordered: list[dict[str, Any]] = []
            for rank, (cid, _sc) in enumerate(fts_ranked[:lim], start=1):
                entry = dict(fts_by_conv[cid])
                entry["search_mode_used"] = "fts"
                entry["semantic_score"] = None
                entry["fts_rank"] = rank
                ordered.append(entry)
            return ordered

        if req_mode == "fts":
            return _finalize_fts()

        if not engine.is_enabled():
            return [] if req_mode == "semantic" else _finalize_fts()

        has_session_vecs = self._has_vectors(ITEM_TYPE_SESSION_MESSAGE, engine.model_key())
        if not has_session_vecs:
            return [] if req_mode == "semantic" else _finalize_fts()

        try:
            vec_hits = self.vector_search(
                ITEM_TYPE_SESSION_MESSAGE,
                raw_query,
                engine,
                limit=max(lim * 8, 60),
            )
        except (SemanticError, Exception):
            return [] if req_mode == "semantic" else _finalize_fts()

        vec_by_conv: dict[str, dict[str, Any]] = {}
        vec_match_counts: dict[str, int] = {}
        vec_ranked: list[tuple[str, float]] = []

        if vec_hits:
            sim_by_msg_id: dict[int, float] = {}
            msg_ids: list[int] = []
            for vh in vec_hits:
                try:
                    mid = int(vh["item_id"])
                except (TypeError, ValueError):
                    continue
                sim_by_msg_id[mid] = float(vh["similarity"])
                msg_ids.append(mid)

            if msg_ids:
                placeholders = ",".join("?" for _ in msg_ids)
                v_params: list[Any] = list(msg_ids)
                v_date_filter = ""
                if cutoff is not None:
                    v_date_filter = "AND m.created_at >= ?"
                    v_params.append(cutoff)

                with self._connect() as conn:
                    v_rows = conn.execute(
                        f"""
                        SELECT
                            m.id,
                            m.conversation_id,
                            m.step_index,
                            m.role,
                            m.content,
                            m.tool_names,
                            m.created_at,
                            s.workspace_path,
                            s.workspace_id,
                            s.model_name,
                            s.turn_count,
                            s.updated_at,
                            s.summary
                        FROM messages m
                        JOIN sessions s ON s.conversation_id = m.conversation_id
                        WHERE m.id IN ({placeholders})
                        {v_date_filter}
                        """,
                        v_params,
                    ).fetchall()

                for r in v_rows:
                    conv_id = r["conversation_id"]
                    sim = sim_by_msg_id.get(int(r["id"]), 0.0)
                    vec_match_counts[conv_id] = vec_match_counts.get(conv_id, 0) + 1
                    prev = vec_by_conv.get(conv_id)
                    if prev is None or sim > prev["_sim"]:
                        snippet_src = r["content"] or (
                            f"[tools: {r['tool_names']}]" if r["tool_names"] else ""
                        )
                        vec_by_conv[conv_id] = {
                            "conversation_id": conv_id,
                            "workspace_path": r["workspace_path"],
                            "workspace_id": r["workspace_id"],
                            "model_name": r["model_name"],
                            "role": r["role"],
                            "step_index": r["step_index"],
                            "created_at": r["created_at"],
                            "updated_at": r["updated_at"],
                            "turn_count": r["turn_count"],
                            "summary": r["summary"],
                            "snippet": _make_snippet(snippet_src, raw_query),
                            "matched_messages": 1,
                            "_sim": sim,
                        }

                vec_items = list(vec_by_conv.values())
                for item in vec_items:
                    item["matched_messages"] = vec_match_counts.get(
                        item["conversation_id"], 1
                    )
                vec_items.sort(key=lambda x: (-x["_sim"], x["updated_at"]), reverse=False)
                vec_ranked = [(item["conversation_id"], float(item["_sim"])) for item in vec_items]

        if req_mode == "semantic":
            sem_results: list[dict[str, Any]] = []
            for rank, (cid, sim) in enumerate(vec_ranked, start=1):
                base = dict(vec_by_conv[cid])
                base.pop("_sim", None)
                recency = _recency_multiplier(base["created_at"] or base["updated_at"], now)
                ws_boost = 1.15 if (target_ws_id and base["workspace_id"] == target_ws_id) else 1.0
                score = sim * (0.85 + 0.15 * recency) * ws_boost
                base["score"] = round(score, 6)
                base["search_mode_used"] = "semantic"
                base["semantic_score"] = round(sim, 4)
                base["fts_rank"] = None
                base["vec_rank"] = rank
                sem_results.append(base)
            sem_results.sort(key=lambda x: (-x["score"], x["updated_at"]), reverse=False)
            return sem_results[:lim]

        fused = rrf_fuse(
            fts_ranked,
            vec_ranked,
            k=cfg.semantic.rrf_k,
            fts_weight=cfg.semantic.fts_weight,
            semantic_weight=cfg.semantic.semantic_weight,
        )
        hybrid_results: list[dict[str, Any]] = []
        for cid, meta in fused.items():
            if cid in fts_by_conv:
                entry = dict(fts_by_conv[cid])
                entry["matched_messages"] = max(
                    fts_match_counts.get(cid, 1), vec_match_counts.get(cid, 0)
                )
            else:
                entry = dict(vec_by_conv[cid])
                entry.pop("_sim", None)

            recency = _recency_multiplier(entry["created_at"] or entry["updated_at"], now)
            ws_boost = 1.15 if (target_ws_id and entry["workspace_id"] == target_ws_id) else 1.0
            final_score = float(meta["rrf_score"]) * (0.85 + 0.15 * recency) * ws_boost
            sem_sc = meta["semantic_score"]

            entry["score"] = round(final_score, 6)
            entry["search_mode_used"] = "hybrid"
            entry["semantic_score"] = round(float(sem_sc), 4) if sem_sc is not None else None
            entry["fts_rank"] = meta["fts_rank"]
            entry["vec_rank"] = meta["vec_rank"]
            hybrid_results.append(entry)

        hybrid_results.sort(key=lambda x: (-x["score"], x["updated_at"]), reverse=False)
        return hybrid_results[:lim]

    def session_get(self, conversation_id: str, max_turns: int = 30) -> dict[str, Any]:
        conv_id = (conversation_id or "").strip()
        with self._connect() as conn:
            sess = conn.execute(
                """
                SELECT conversation_id, workspace_path, workspace_id, model_name,
                       transcript_path, byte_offset, turn_count,
                       first_seen_at, updated_at, summary
                FROM sessions
                WHERE conversation_id = ?
                """,
                (conv_id,),
            ).fetchone()

            if sess is None:
                return {
                    "ok": False,
                    "error": "NOT_FOUND",
                    "conversation_id": conv_id,
                    "messages": [],
                }

            msg_rows = conn.execute(
                """
                SELECT id, step_index, role, content, tool_names, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY step_index ASC, id ASC
                """,
                (conv_id,),
            ).fetchall()

        all_messages = [
            {
                "id": m["id"],
                "step_index": m["step_index"],
                "role": m["role"],
                "content": m["content"],
                "tool_names": [t for t in m["tool_names"].split(",") if t],
                "created_at": m["created_at"],
            }
            for m in msg_rows
        ]

        total_messages = len(all_messages)
        cap_turns = max(1, int(max_turns))
        user_indices = [i for i, m in enumerate(all_messages) if m["role"] == "user"]
        truncated = False
        if len(user_indices) > cap_turns:
            start_idx = user_indices[-cap_turns]
            selected = all_messages[start_idx:]
            truncated = True
        elif not user_indices and total_messages > cap_turns:
            selected = all_messages[-cap_turns:]
            truncated = True
        else:
            selected = all_messages

        return {
            "ok": True,
            "conversation_id": sess["conversation_id"],
            "workspace_path": sess["workspace_path"],
            "workspace_id": sess["workspace_id"],
            "model_name": sess["model_name"],
            "transcript_path": sess["transcript_path"],
            "turn_count": sess["turn_count"],
            "first_seen_at": sess["first_seen_at"],
            "updated_at": sess["updated_at"],
            "summary": sess["summary"],
            "total_messages": total_messages,
            "truncated": truncated,
            "messages": selected,
        }

    # ------------------------------------------------------------------
    # Long-term overflow Vault
    # ------------------------------------------------------------------
    def vault_save(
        self,
        title: str,
        content: str,
        tags: list[str] | None = None,
        workspace_path: str = "",
        source_conversation_id: str = "",
        confidence: float = 1.0,
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        clean_content = (content or "").replace("\r\n", "\n").strip()
        if not clean_title or not clean_content:
            return {
                "ok": False,
                "error": "INVALID_ARGS",
                "message": "Both 'title' and 'content' must be non-empty.",
            }

        clean_tags: list[str] = []
        seen_tags: set[str] = set()
        for t in tags or []:
            ts = str(t).strip()
            if ts and ts.lower() not in seen_tags:
                seen_tags.add(ts.lower())
                clean_tags.append(ts)

        combined_check = f"{clean_title}\n{clean_content}\n{' '.join(clean_tags)}"
        scan = scan_content(combined_check)
        if not scan["ok"]:
            return {
                "ok": False,
                "error": "SECURITY_BLOCKED",
                "message": "Vault note blocked by security scanner.",
                "issues": scan["issues"],
            }

        ws_path = (workspace_path or "").strip()
        ws_id = workspace_id(ws_path) if ws_path else ""
        conf = max(0.0, min(1.0, float(confidence)))
        now = utc_now_iso()
        tags_json = json.dumps(clean_tags, ensure_ascii=False)

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO vault
                    (title, content, tags_json, workspace_id, workspace_path,
                     source_conversation_id, confidence, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_title,
                    clean_content,
                    tags_json,
                    ws_id,
                    ws_path,
                    (source_conversation_id or "").strip(),
                    conf,
                    now,
                    now,
                ),
            )
            note_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO vault_fts
                    (rowid, tokenized_title, tokenized_content, tokenized_tags)
                VALUES (?, ?, ?, ?)
                """,
                (
                    note_id,
                    tokenize_for_fts(clean_title),
                    tokenize_for_fts(clean_content),
                    tokenize_for_fts(" ".join(clean_tags)),
                ),
            )

        embedded = False
        try:
            cfg = self._load_config()
            if cfg.semantic.is_enabled() and cfg.semantic.embed_on_save:
                engine = SemanticEngine(cfg)
                short_timeout = min(float(cfg.semantic.timeout_sec), 3.0)
                doc_text = _vault_embed_text(clean_title, clean_content, clean_tags)
                embedded = self.upsert_embedding(
                    ITEM_TYPE_VAULT,
                    str(note_id),
                    doc_text,
                    engine,
                    timeout_override=short_timeout,
                )
        except Exception:
            embedded = False

        return {
            "ok": True,
            "id": note_id,
            "title": clean_title,
            "tags": clean_tags,
            "workspace_id": ws_id,
            "workspace_path": ws_path,
            "source_conversation_id": (source_conversation_id or "").strip(),
            "confidence": conf,
            "created_at": now,
            "embedded": embedded,
        }

    def vault_search(
        self,
        query: str,
        tags: list[str] | None = None,
        workspace_path: str | None = None,
        limit: int = 10,
        search_mode: str = "hybrid",
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 100))
        req_tags = {str(t).strip().lower() for t in (tags or []) if str(t).strip()}
        target_ws_id = workspace_id(workspace_path) if workspace_path else ""
        now = datetime.now(timezone.utc)
        raw_query = (query or "").strip()

        req_mode = (search_mode or "hybrid").strip().lower()
        if req_mode not in ("hybrid", "fts", "semantic"):
            req_mode = "hybrid"

        if not raw_query:
            results: list[dict[str, Any]] = []
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id, title, content, tags_json, workspace_id, workspace_path,
                           source_conversation_id, confidence, created_at, updated_at
                    FROM vault
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (max(lim * 5, 50),),
                ).fetchall()
            for r in rows:
                note_tags = json.loads(r["tags_json"] or "[]")
                if req_tags and not req_tags.issubset({t.lower() for t in note_tags}):
                    continue
                ws_boost = 1.3 if (target_ws_id and r["workspace_id"] == target_ws_id) else 1.0
                score = _recency_multiplier(r["updated_at"], now) * ws_boost * (0.7 + 0.3 * float(r["confidence"]))
                results.append(
                    {
                        "id": r["id"],
                        "title": r["title"],
                        "content": r["content"],
                        "snippet": _make_snippet(r["content"], ""),
                        "tags": note_tags,
                        "workspace_id": r["workspace_id"],
                        "workspace_path": r["workspace_path"],
                        "source_conversation_id": r["source_conversation_id"],
                        "confidence": r["confidence"],
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                        "score": round(score, 4),
                        "search_mode_used": "fts",
                        "semantic_score": None,
                        "fts_rank": None,
                    }
                )
            results.sort(key=lambda x: (-x["score"], -x["id"]))
            return results[:lim]

        cfg = self._load_config()
        engine = SemanticEngine(cfg)

        fts_by_id: dict[str, dict[str, Any]] = {}
        fts_ranked: list[tuple[str, float]] = []

        if req_mode in ("fts", "hybrid"):
            fts_query = build_fts_query(raw_query)
            if fts_query:
                try:
                    with self._connect() as conn:
                        rows = conn.execute(
                            """
                            SELECT
                                v.id, v.title, v.content, v.tags_json, v.workspace_id,
                                v.workspace_path, v.source_conversation_id, v.confidence,
                                v.created_at, v.updated_at,
                                bm25(vault_fts, 3.0, 1.0, 2.0) AS bm25_rank
                            FROM vault_fts
                            JOIN vault v ON v.id = vault_fts.rowid
                            WHERE vault_fts MATCH ?
                            ORDER BY bm25_rank ASC
                            LIMIT ?
                            """,
                            (fts_query, max(lim * 5, 50)),
                        ).fetchall()
                except sqlite3.OperationalError:
                    rows = []

                fts_items: list[dict[str, Any]] = []
                for r in rows:
                    note_tags = json.loads(r["tags_json"] or "[]")
                    if req_tags and not req_tags.issubset({t.lower() for t in note_tags}):
                        continue
                    bm25_mag = max(0.01, -float(r["bm25_rank"]))
                    relevance = 1.0 + bm25_mag
                    recency = _recency_multiplier(r["updated_at"], now)
                    ws_boost = 1.3 if (target_ws_id and r["workspace_id"] == target_ws_id) else 1.0
                    conf_mult = 0.7 + 0.3 * float(r["confidence"])
                    score = relevance * recency * ws_boost * conf_mult

                    item = {
                        "id": r["id"],
                        "title": r["title"],
                        "content": r["content"],
                        "snippet": _make_snippet(r["content"], raw_query),
                        "tags": note_tags,
                        "workspace_id": r["workspace_id"],
                        "workspace_path": r["workspace_path"],
                        "source_conversation_id": r["source_conversation_id"],
                        "confidence": r["confidence"],
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                        "score": round(score, 4),
                    }
                    fts_by_id[str(r["id"])] = item
                    fts_items.append(item)

                fts_items.sort(key=lambda x: (-x["score"], -x["id"]))
                fts_ranked = [(str(item["id"]), float(item["score"])) for item in fts_items]

        def _finalize_fts() -> list[dict[str, Any]]:
            ordered: list[dict[str, Any]] = []
            for rank, (nid_str, _sc) in enumerate(fts_ranked[:lim], start=1):
                entry = dict(fts_by_id[nid_str])
                entry["search_mode_used"] = "fts"
                entry["semantic_score"] = None
                entry["fts_rank"] = rank
                ordered.append(entry)
            return ordered

        if req_mode == "fts":
            return _finalize_fts()

        if not engine.is_enabled():
            return [] if req_mode == "semantic" else _finalize_fts()

        has_vault_vecs = self._has_vectors(ITEM_TYPE_VAULT, engine.model_key())
        if not has_vault_vecs:
            return [] if req_mode == "semantic" else _finalize_fts()

        try:
            vec_hits = self.vector_search(
                ITEM_TYPE_VAULT,
                raw_query,
                engine,
                limit=max(lim * 5, 50),
            )
        except (SemanticError, Exception):
            return [] if req_mode == "semantic" else _finalize_fts()

        vec_by_id: dict[str, dict[str, Any]] = {}
        vec_ranked: list[tuple[str, float]] = []

        if vec_hits:
            sim_by_id: dict[int, float] = {}
            note_ids: list[int] = []
            for vh in vec_hits:
                try:
                    nid = int(vh["item_id"])
                except (TypeError, ValueError):
                    continue
                sim_by_id[nid] = float(vh["similarity"])
                note_ids.append(nid)

            if note_ids:
                placeholders = ",".join("?" for _ in note_ids)
                with self._connect() as conn:
                    v_rows = conn.execute(
                        f"""
                        SELECT id, title, content, tags_json, workspace_id, workspace_path,
                               source_conversation_id, confidence, created_at, updated_at
                        FROM vault
                        WHERE id IN ({placeholders})
                        """,
                        note_ids,
                    ).fetchall()

                row_map = {int(r["id"]): r for r in v_rows}
                for nid in note_ids:
                    r = row_map.get(nid)
                    if r is None:
                        continue
                    note_tags = json.loads(r["tags_json"] or "[]")
                    if req_tags and not req_tags.issubset({t.lower() for t in note_tags}):
                        continue
                    sim = sim_by_id[nid]
                    nid_str = str(nid)
                    vec_by_id[nid_str] = {
                        "id": r["id"],
                        "title": r["title"],
                        "content": r["content"],
                        "snippet": _make_snippet(r["content"], raw_query),
                        "tags": note_tags,
                        "workspace_id": r["workspace_id"],
                        "workspace_path": r["workspace_path"],
                        "source_conversation_id": r["source_conversation_id"],
                        "confidence": r["confidence"],
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                    vec_ranked.append((nid_str, sim))

        if req_mode == "semantic":
            sem_results: list[dict[str, Any]] = []
            for rank, (nid_str, sim) in enumerate(vec_ranked, start=1):
                entry = dict(vec_by_id[nid_str])
                recency = _recency_multiplier(entry["updated_at"], now)
                ws_boost = 1.15 if (target_ws_id and entry["workspace_id"] == target_ws_id) else 1.0
                conf_mult = 0.85 + 0.15 * float(entry["confidence"])
                score = sim * (0.85 + 0.15 * recency) * ws_boost * conf_mult
                entry["score"] = round(score, 6)
                entry["search_mode_used"] = "semantic"
                entry["semantic_score"] = round(sim, 4)
                entry["fts_rank"] = None
                entry["vec_rank"] = rank
                sem_results.append(entry)
            sem_results.sort(key=lambda x: (-x["score"], -x["id"]))
            return sem_results[:lim]

        fused = rrf_fuse(
            fts_ranked,
            vec_ranked,
            k=cfg.semantic.rrf_k,
            fts_weight=cfg.semantic.fts_weight,
            semantic_weight=cfg.semantic.semantic_weight,
        )
        hybrid_results: list[dict[str, Any]] = []
        for nid_str, meta in fused.items():
            entry = dict(fts_by_id[nid_str] if nid_str in fts_by_id else vec_by_id[nid_str])
            recency = _recency_multiplier(entry["updated_at"], now)
            ws_boost = 1.15 if (target_ws_id and entry["workspace_id"] == target_ws_id) else 1.0
            conf_mult = 0.9 + 0.1 * float(entry["confidence"])
            final_score = float(meta["rrf_score"]) * (0.85 + 0.15 * recency) * ws_boost * conf_mult
            sem_sc = meta["semantic_score"]

            entry["score"] = round(final_score, 6)
            entry["search_mode_used"] = "hybrid"
            entry["semantic_score"] = round(float(sem_sc), 4) if sem_sc is not None else None
            entry["fts_rank"] = meta["fts_rank"]
            entry["vec_rank"] = meta["vec_rank"]
            hybrid_results.append(entry)

        hybrid_results.sort(key=lambda x: (-x["score"], -x["id"]))
        return hybrid_results[:lim]

    def vault_delete(self, note_id: int) -> dict[str, Any]:
        nid = int(note_id)
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM vault WHERE id = ?", (nid,))
            if cur.rowcount == 0:
                return {"ok": False, "error": "NOT_FOUND", "id": nid}
            conn.execute("DELETE FROM vault_fts WHERE rowid = ?", (nid,))
            conn.execute(
                "DELETE FROM embeddings WHERE item_type = ? AND item_id = ?",
                (ITEM_TYPE_VAULT, str(nid)),
            )
        return {"ok": True, "deleted": True, "id": nid}

    # ------------------------------------------------------------------
    # Procedural memory: skill usage tracking & lifecycle audit
    # ------------------------------------------------------------------
    def skill_record_use(
        self,
        skill_name: str,
        skill_path: str = "",
        source: str = "hook",
    ) -> dict[str, Any]:
        name = (skill_name or "").strip()
        if not name:
            return {"ok": False, "error": "INVALID_SKILL_NAME"}

        now = utc_now_iso()
        path_str = (skill_path or "").strip()
        src = (source or "hook").strip()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO skill_usage
                    (skill_name, skill_path, use_count, first_used_at, last_used_at, source)
                VALUES (?, ?, 1, ?, ?, ?)
                ON CONFLICT(skill_name) DO UPDATE SET
                    use_count    = skill_usage.use_count + 1,
                    last_used_at = excluded.last_used_at,
                    skill_path   = CASE WHEN excluded.skill_path != '' THEN excluded.skill_path ELSE skill_usage.skill_path END,
                    source       = excluded.source
                """,
                (name, path_str, now, now, src),
            )
            row = conn.execute(
                """
                SELECT skill_name, skill_path, use_count, first_used_at, last_used_at, source
                FROM skill_usage
                WHERE skill_name = ?
                """,
                (name,),
            ).fetchone()

        result = dict(row) if row is not None else {"skill_name": name}
        result["ok"] = True
        return result

    def skill_audit(
        self,
        skill_roots: list[str] | None = None,
        stale_days: int = 14,
        archive_days: int = 30,
    ) -> dict[str, Any]:
        """Audit skills across global + plugin skill directories (or explicit skill_roots).

        When ``skill_roots is None``, discovers skills from BOTH ``~/.gemini/config/skills/``
        AND installed plugins (``~/.gemini/config/plugins/*/skills/``), deduplicating by
        resolved ``SKILL.md`` path. When ``skill_roots`` is explicitly provided, scans ONLY
        those directories for isolated testing.
        """
        if skill_roots is None:
            roots = default_skill_roots()
        else:
            roots = [Path(os.path.expanduser(str(r))) for r in skill_roots if str(r).strip()]

        discovered: dict[str, dict[str, Any]] = {}
        seen_resolved_paths: set[str] = set()

        for root in roots:
            if not root.is_dir():
                continue
            try:
                children = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for child in children:
                if not child.is_dir():
                    continue
                if child.name.startswith(".") or child.name == "_archived":
                    continue
                skill_md = child / "SKILL.md"
                if not skill_md.is_file():
                    continue
                try:
                    resolved_key = os.path.normcase(str(skill_md.resolve()))
                except OSError:
                    resolved_key = os.path.normcase(str(skill_md))
                if resolved_key in seen_resolved_paths:
                    continue
                seen_resolved_paths.add(resolved_key)

                name, desc = _parse_skill_frontmatter(skill_md)
                if name not in discovered:
                    discovered[name] = {
                        "skill_name": name,
                        "skill_path": str(skill_md),
                        "description": desc,
                        "on_disk": True,
                    }

        with self._connect() as conn:
            usage_rows = conn.execute(
                """
                SELECT skill_name, skill_path, use_count, first_used_at, last_used_at, source
                FROM skill_usage
                """
            ).fetchall()

        usage_map = {r["skill_name"]: dict(r) for r in usage_rows}
        all_names = sorted(set(discovered.keys()) | set(usage_map.keys()))
        now = datetime.now(timezone.utc)

        buckets: dict[str, list[dict[str, Any]]] = {
            "active": [],
            "stale": [],
            "archive_candidate": [],
            "never_used": [],
        }
        all_items: list[dict[str, Any]] = []

        for name in all_names:
            disk = discovered.get(name)
            usage = usage_map.get(name)

            if usage is None or int(usage.get("use_count", 0)) <= 0:
                status = "never_used"
                days_since: float | None = None
            else:
                last_dt = parse_iso_utc(usage.get("last_used_at"))
                if last_dt is None:
                    days_since = None
                    status = "stale"
                else:
                    days_since = round(max(0.0, (now - last_dt).total_seconds() / 86400.0), 2)
                    if days_since >= archive_days:
                        status = "archive_candidate"
                    elif days_since >= stale_days:
                        status = "stale"
                    else:
                        status = "active"

            item = {
                "skill_name": name,
                "skill_path": (disk["skill_path"] if disk else (usage["skill_path"] if usage else "")),
                "description": disk["description"] if disk else "",
                "on_disk": disk is not None,
                "status": status,
                "use_count": int(usage["use_count"]) if usage else 0,
                "first_used_at": usage["first_used_at"] if usage else "",
                "last_used_at": usage["last_used_at"] if usage else "",
                "days_since_use": days_since,
                "source": usage["source"] if usage else "",
            }
            buckets[status].append(item)
            all_items.append(item)

        return {
            "ok": True,
            "stale_days": int(stale_days),
            "archive_days": int(archive_days),
            "roots": [str(r) for r in roots],
            "summary": {
                "total": len(all_items),
                "active": len(buckets["active"]),
                "stale": len(buckets["stale"]),
                "archive_candidate": len(buckets["archive_candidate"]),
                "never_used": len(buckets["never_used"]),
            },
            "active": buckets["active"],
            "stale": buckets["stale"],
            "archive_candidate": buckets["archive_candidate"],
            "never_used": buckets["never_used"],
            "skills": all_items,
        }

    # ------------------------------------------------------------------
    # Background review queue
    # ------------------------------------------------------------------
    def review_queue_get(self, conversation_id: str) -> dict[str, Any] | None:
        conv_id = (conversation_id or "").strip()
        if not conv_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT conversation_id, workspace_path, status, new_turns,
                       queued_at, reviewed_at, summary
                FROM review_queue
                WHERE conversation_id = ?
                """,
                (conv_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def review_queue_list(
        self,
        status: str = "pending",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 200))
        st = (status or "").strip().lower()
        params: list[Any] = []
        where = ""
        if st and st != "all":
            where = "WHERE rq.status = ?"
            params.append(st)
        params.append(lim)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    rq.conversation_id,
                    rq.workspace_path,
                    rq.status,
                    rq.new_turns,
                    rq.queued_at,
                    rq.reviewed_at,
                    rq.summary,
                    COALESCE(s.turn_count, 0) AS turn_count,
                    COALESCE(s.model_name, '') AS model_name,
                    COALESCE(s.updated_at, rq.queued_at) AS updated_at
                FROM review_queue rq
                LEFT JOIN sessions s ON s.conversation_id = rq.conversation_id
                {where}
                ORDER BY rq.queued_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def review_queue_mark(
        self,
        conversation_id: str,
        status: str = "reviewed",
        summary: str = "",
    ) -> dict[str, Any]:
        conv_id = (conversation_id or "").strip()
        if not conv_id:
            return {"ok": False, "error": "INVALID_ARGS", "message": "conversation_id is required."}

        new_status = (status or "reviewed").strip().lower()
        now = utc_now_iso()
        reviewed_at = now if new_status != "pending" else ""
        clean_summary = (summary or "").strip()

        with self._connect() as conn:
            row = conn.execute(
                "SELECT conversation_id, workspace_path, summary FROM review_queue WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()

            if row is None:
                sess = conn.execute(
                    "SELECT workspace_path, summary FROM sessions WHERE conversation_id = ?",
                    (conv_id,),
                ).fetchone()
                if sess is None:
                    return {
                        "ok": False,
                        "error": "NOT_FOUND",
                        "conversation_id": conv_id,
                    }
                conn.execute(
                    """
                    INSERT INTO review_queue
                        (conversation_id, workspace_path, status, new_turns, queued_at, reviewed_at, summary)
                    VALUES (?, ?, ?, 0, ?, ?, ?)
                    """,
                    (
                        conv_id,
                        sess["workspace_path"],
                        new_status,
                        now,
                        reviewed_at,
                        clean_summary or sess["summary"],
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE review_queue
                    SET status      = ?,
                        reviewed_at = ?,
                        new_turns   = CASE WHEN ? = 'reviewed' THEN 0 ELSE new_turns END,
                        summary     = CASE WHEN ? != '' THEN ? ELSE summary END
                    WHERE conversation_id = ?
                    """,
                    (
                        new_status,
                        reviewed_at,
                        new_status,
                        clean_summary,
                        clean_summary,
                        conv_id,
                    ),
                )

            updated = conn.execute(
                """
                SELECT conversation_id, workspace_path, status, new_turns,
                       queued_at, reviewed_at, summary
                FROM review_queue
                WHERE conversation_id = ?
                """,
                (conv_id,),
            ).fetchone()

        res = dict(updated) if updated is not None else {"conversation_id": conv_id}
        res["ok"] = True
        return res

    # ------------------------------------------------------------------
    # Automatic background review candidates & execution history
    # ------------------------------------------------------------------
    def _candidate_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["tags"] = json.loads(d.get("tags_json") or "[]")
        except (TypeError, json.JSONDecodeError):
            d["tags"] = []
        return d

    def candidate_add(
        self,
        target: str,
        content: str,
        *,
        conversation_id: str = "",
        workspace_path: str = "",
        title: str = "",
        tags: list[str] | None = None,
        confidence: float = 0.8,
        source_mode: str = "heuristic",
        reason: str = "",
    ) -> dict[str, Any]:
        """Add an extracted memory candidate to review_candidates (deduplicates pending identical content)."""
        t_key = (target or "").strip().lower()
        if t_key not in VALID_CANDIDATE_TARGETS:
            return {
                "ok": False,
                "error": "INVALID_TARGET",
                "message": f"Invalid candidate target {target!r}; expected one of {VALID_CANDIDATE_TARGETS}.",
            }

        clean_content = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not clean_content:
            return {
                "ok": False,
                "error": "EMPTY_CONTENT",
                "message": "Candidate content cannot be empty.",
            }

        clean_title = (title or "").strip()
        clean_tags: list[str] = []
        seen_tags: set[str] = set()
        for t in tags or []:
            ts = str(t).strip()
            if ts and ts.lower() not in seen_tags:
                seen_tags.add(ts.lower())
                clean_tags.append(ts)

        combined_check = f"{clean_title}\n{clean_content}\n{' '.join(clean_tags)}"
        scan = scan_content(combined_check)
        if not scan["ok"]:
            return {
                "ok": False,
                "error": "SECURITY_BLOCKED",
                "message": "Candidate blocked by security scanner.",
                "issues": scan["issues"],
            }

        norm_new = _norm_dedup_key(clean_content)
        norm_title = _norm_dedup_key(clean_title)
        conf = round(max(0.0, min(1.0, float(confidence))), 3)
        now = utc_now_iso()
        tags_json = json.dumps(clean_tags, ensure_ascii=False)

        with self._connect() as conn:
            pending_rows = conn.execute(
                """
                SELECT id, target, title, content, conversation_id, workspace_path,
                       tags_json, confidence, source_mode, status, reason, created_at, resolved_at
                FROM review_candidates
                WHERE status = 'pending' AND target = ?
                """,
                (t_key,),
            ).fetchall()

            for row in pending_rows:
                same_content = _norm_dedup_key(row["content"]) == norm_new
                same_vault = (
                    t_key == "vault"
                    and same_content
                    and (not norm_title or _norm_dedup_key(row["title"]) == norm_title)
                )
                if (t_key != "vault" and same_content) or same_vault:
                    existing = self._candidate_row_to_dict(row)
                    existing["ok"] = True
                    existing["added"] = False
                    existing["duplicate"] = True
                    return existing

            cur = conn.execute(
                """
                INSERT INTO review_candidates
                    (conversation_id, workspace_path, target, title, content, tags_json,
                     confidence, source_mode, status, reason, created_at, resolved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, '')
                """,
                (
                    (conversation_id or "").strip(),
                    (workspace_path or "").strip(),
                    t_key,
                    clean_title,
                    clean_content,
                    tags_json,
                    conf,
                    (source_mode or "heuristic").strip(),
                    (reason or "").strip(),
                    now,
                ),
            )
            cand_id = int(cur.lastrowid)
            created_row = conn.execute(
                """
                SELECT id, conversation_id, workspace_path, target, title, content,
                       tags_json, confidence, source_mode, status, reason, created_at, resolved_at
                FROM review_candidates
                WHERE id = ?
                """,
                (cand_id,),
            ).fetchone()

        result = self._candidate_row_to_dict(created_row) if created_row else {"id": cand_id}
        result["ok"] = True
        result["added"] = True
        result["duplicate"] = False
        return result

    def candidate_get(self, candidate_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, conversation_id, workspace_path, target, title, content,
                       tags_json, confidence, source_mode, status, reason, created_at, resolved_at
                FROM review_candidates
                WHERE id = ?
                """,
                (int(candidate_id),),
            ).fetchone()
        return self._candidate_row_to_dict(row) if row is not None else None

    def candidate_list(
        self,
        status: str = "pending",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 200))
        st = (status or "").strip().lower()
        params: list[Any] = []
        where = ""
        if st and st != "all":
            where = "WHERE status = ?"
            params.append(st)
        params.append(lim)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, conversation_id, workspace_path, target, title, content,
                       tags_json, confidence, source_mode, status, reason, created_at, resolved_at
                FROM review_candidates
                {where}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._candidate_row_to_dict(r) for r in rows]

    def candidate_resolve(
        self,
        candidate_id: int,
        action: str = "accept",
        store: Any | None = None,
    ) -> dict[str, Any]:
        """Accept or dismiss a pending review candidate.

        When ``action == 'accept'``, writes the candidate to curated memory (via ``store.add``)
        or ``vault_save`` with full security scanning and automatic overflow-to-Vault fallback.
        """
        cid = int(candidate_id)
        act = (action or "").strip().lower()
        if act not in ("accept", "dismiss"):
            return {
                "ok": False,
                "error": "INVALID_ACTION",
                "id": cid,
                "message": f"Invalid action {action!r}; expected 'accept' or 'dismiss'.",
            }

        cand = self.candidate_get(cid)
        if cand is None:
            return {
                "ok": False,
                "error": "NOT_FOUND",
                "id": cid,
                "message": f"Review candidate {cid} not found.",
            }

        if cand["status"] != "pending":
            return {
                "ok": False,
                "error": "ALREADY_RESOLVED",
                "id": cid,
                "status": cand["status"],
                "message": f"Review candidate {cid} is already {cand['status']}.",
            }

        now = utc_now_iso()
        if act == "dismiss":
            with self._connect() as conn:
                conn.execute(
                    "UPDATE review_candidates SET status = 'dismissed', resolved_at = ? WHERE id = ?",
                    (now, cid),
                )
            return {
                "ok": True,
                "id": cid,
                "action": "dismiss",
                "status": "dismissed",
                "resolved_at": now,
            }

        # Action == "accept"
        target = str(cand["target"]).strip().lower()
        content = str(cand["content"] or "").strip()
        title = str(cand["title"] or "").strip()
        tags = list(cand.get("tags") or [])
        ws_path = str(cand.get("workspace_path") or "").strip()
        conv_id = str(cand.get("conversation_id") or "").strip()
        conf = float(cand.get("confidence", 0.8))

        scan = scan_content(f"{title}\n{content}\n{' '.join(tags)}")
        if not scan["ok"]:
            return {
                "ok": False,
                "error": "SECURITY_BLOCKED",
                "id": cid,
                "message": "Candidate blocked by security scanner during acceptance.",
                "issues": scan["issues"],
            }

        written: dict[str, Any]
        if target == "vault":
            v_title = title or (content.splitlines()[0][:64].strip() or f"Auto Review Note #{cid}")
            v_tags = list(dict.fromkeys([*tags, "auto-review"]))
            v_res = self.vault_save(
                title=v_title,
                content=content,
                tags=v_tags,
                workspace_path=ws_path,
                source_conversation_id=conv_id,
                confidence=conf,
            )
            if not v_res.get("ok"):
                return {
                    "ok": False,
                    "error": v_res.get("error", "VAULT_SAVE_FAILED"),
                    "id": cid,
                    "message": v_res.get("message", "Failed saving candidate to Vault."),
                    "details": v_res,
                }
            written = {
                "target": "vault",
                "vault_id": v_res["id"],
                "overflowed": False,
            }
        else:
            eff_target = target
            if eff_target == "project" and not ws_path:
                eff_target = "memory"

            if store is None:
                try:
                    from .store import MemoryStore as _MS
                except ImportError:  # pragma: no cover
                    from store import MemoryStore as _MS
                mem_store = _MS(data_dir=self.data_dir, db=self)
            else:
                mem_store = store

            add_res = mem_store.add(
                target=eff_target,
                content=content,
                workspace_path=ws_path if eff_target == "project" else None,
                conversation_id=conv_id,
                reason=f"auto_review_candidate:{cid}",
            )
            if add_res.get("ok"):
                written = {
                    "target": eff_target,
                    "revision_id": add_res.get("revision_id"),
                    "overflowed": False,
                }
            elif add_res.get("error") == "DUPLICATE":
                written = {
                    "target": eff_target,
                    "duplicate": True,
                    "overflowed": False,
                }
            elif add_res.get("error") == "CAPACITY_EXCEEDED":
                v_title = title or f"[Auto Review/{eff_target}] {content.splitlines()[0][:60].strip()}"
                v_tags = list(dict.fromkeys([*tags, "auto-review", eff_target, "overflow"]))
                v_res = self.vault_save(
                    title=v_title,
                    content=content,
                    tags=v_tags,
                    workspace_path=ws_path,
                    source_conversation_id=conv_id,
                    confidence=conf,
                )
                if not v_res.get("ok"):
                    return {
                        "ok": False,
                        "error": v_res.get("error", "OVERFLOW_VAULT_FAILED"),
                        "id": cid,
                        "message": v_res.get("message", "Curated layer full and Vault overflow failed."),
                        "details": v_res,
                    }
                written = {
                    "target": "vault",
                    "original_target": eff_target,
                    "vault_id": v_res["id"],
                    "overflowed": True,
                }
            else:
                return {
                    "ok": False,
                    "error": add_res.get("error", "MEMORY_ADD_FAILED"),
                    "id": cid,
                    "message": add_res.get("message", "Failed writing candidate to curated memory."),
                    "details": add_res,
                }

        with self._connect() as conn:
            conn.execute(
                "UPDATE review_candidates SET status = 'accepted', resolved_at = ? WHERE id = ?",
                (now, cid),
            )

        return {
            "ok": True,
            "id": cid,
            "action": "accept",
            "status": "accepted",
            "resolved_at": now,
            "target": written["target"],
            "written": written,
        }

    def record_auto_review_run(
        self,
        *,
        conversation_id: str = "",
        workspace_path: str = "",
        mode: str = "",
        status: str = "ok",
        extracted_count: int = 0,
        applied_count: int = 0,
        candidate_count: int = 0,
        summary: str = "",
        error: str = "",
        duration_ms: float = 0.0,
    ) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO auto_review_runs
                    (conversation_id, workspace_path, mode, status,
                     extracted_count, applied_count, candidate_count,
                     summary, error, duration_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (conversation_id or "").strip(),
                    (workspace_path or "").strip(),
                    (mode or "").strip(),
                    (status or "ok").strip(),
                    int(extracted_count),
                    int(applied_count),
                    int(candidate_count),
                    (summary or "").strip(),
                    (error or "").strip(),
                    round(float(duration_ms), 2),
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_auto_review_runs(self, limit: int = 15) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 100))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, conversation_id, workspace_path, mode, status,
                       extracted_count, applied_count, candidate_count,
                       summary, error, duration_ms, created_at
                FROM auto_review_runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
        return [dict(r) for r in rows]

    def last_auto_review_time(self, conversation_id: str) -> str:
        """Return ISO-8601 UTC timestamp of the most recent non-skipped auto-review run for a session."""
        conv_id = (conversation_id or "").strip()
        if not conv_id:
            return ""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT created_at
                FROM auto_review_runs
                WHERE conversation_id = ? AND status != 'skipped'
                ORDER BY id DESC
                LIMIT 1
                """,
                (conv_id,),
            ).fetchone()
        return str(row["created_at"]) if row is not None else ""

    # ------------------------------------------------------------------
    # Aggregate telemetry / status
    # ------------------------------------------------------------------
    def get_stats(self, workspace_path: str | None = None) -> dict[str, Any]:
        ws_id = workspace_id(workspace_path) if workspace_path else ""
        cfg = self._load_config()
        with self._connect() as conn:
            sessions_count = int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            messages_count = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
            vault_count = int(conn.execute("SELECT COUNT(*) FROM vault").fetchone()[0])
            revisions_count = int(conn.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0])
            skills_tracked = int(conn.execute("SELECT COUNT(*) FROM skill_usage").fetchone()[0])
            pending_reviews = int(
                conn.execute(
                    "SELECT COUNT(*) FROM review_queue WHERE status = 'pending'"
                ).fetchone()[0]
            )
            pending_candidates = int(
                conn.execute(
                    "SELECT COUNT(*) FROM review_candidates WHERE status = 'pending'"
                ).fetchone()[0]
            )
            auto_review_runs = int(
                conn.execute("SELECT COUNT(*) FROM auto_review_runs").fetchone()[0]
            )

            ws_sessions = 0
            ws_vault = 0
            if ws_id:
                ws_sessions = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM sessions WHERE workspace_id = ?",
                        (ws_id,),
                    ).fetchone()[0]
                )
                ws_vault = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM vault WHERE workspace_id = ?",
                        (ws_id,),
                    ).fetchone()[0]
                )

            recent_rev_rows = conn.execute(
                """
                SELECT id, target, workspace_id, conversation_id, reason, created_at
                FROM memory_revisions
                ORDER BY id DESC
                LIMIT 5
                """
            ).fetchall()

        db_size = self.db_path.stat().st_size if self.db_path.is_file() else 0
        return {
            "data_dir": str(self.data_dir),
            "db_path": str(self.db_path),
            "db_size_bytes": db_size,
            "workspace_id": ws_id,
            "sessions_count": sessions_count,
            "workspace_sessions_count": ws_sessions,
            "messages_count": messages_count,
            "vault_count": vault_count,
            "workspace_vault_count": ws_vault,
            "revisions_count": revisions_count,
            "skills_tracked_count": skills_tracked,
            "pending_reviews_count": pending_reviews,
            "pending_candidates_count": pending_candidates,
            "auto_review_runs_count": auto_review_runs,
            "recent_revisions": [dict(r) for r in recent_rev_rows],
            "vector": self.get_vector_stats(cfg),
            "auto_review": public_auto_review_dict(cfg),
        }
