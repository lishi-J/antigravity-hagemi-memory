#!/usr/bin/env python3
"""Standalone CLI runner & Markdown status/digest renderer for Hagemi Memory.

Subcommands:
- status [--workspace PATH]
- digest [--limit N] [--workspace PATH]
- auto-review [--conversation ID] [--workspace PATH] [--dry-run] [--force]
- import [--source DIR] [--workspace PATH]
- export --dest DIR [--workspace PATH]
- index --conversation ID --transcript PATH [--workspace PATH] [--model MODEL]
- reindex [--scope all|vault|sessions] [--limit N] [--force]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent
for _p in (str(PLUGIN_ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _configure_utf8_stdio() -> None:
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


def _import_storage():
    try:
        from scripts import config as cfg_mod
        from scripts.db import MemoryDB, default_skill_roots
        from scripts.store import MemoryStore
        return cfg_mod, MemoryDB, MemoryStore, default_skill_roots
    except ImportError:
        import config as cfg_mod
        from db import MemoryDB, default_skill_roots
        from store import MemoryStore
        return cfg_mod, MemoryDB, MemoryStore, default_skill_roots


def _import_auto_review():
    try:
        from scripts.auto_review import run_auto_review
        return run_auto_review
    except ImportError:
        from auto_review import run_auto_review
        return run_auto_review


def render_fill_bar(used: int, limit: int, width: int = 10) -> str:
    """Render a compact Unicode progress bar like [██████░░░░]."""
    if limit <= 0:
        return "[" + "░" * width + "]"
    ratio = max(0.0, min(1.0, used / float(limit)))
    filled = int(round(ratio * width))
    if used > 0 and filled == 0:
        filled = 1
    filled = min(width, filled)
    return "[" + ("█" * filled) + ("░" * (width - filled)) + "]"


def discover_skill_roots(workspace_path: str | None = None) -> list[str] | None:
    """Return global + plugin + workspace skill directories, or None to use db defaults."""
    ws_roots: list[str] = []
    if workspace_path:
        ws = Path(workspace_path)
        for rel in (".agents/skills", ".agent/skills", "_agents/skills", "_agent/skills"):
            cand = ws / rel
            if cand.is_dir():
                ws_roots.append(str(cand))
    if not ws_roots:
        return None
    _, _, _, default_roots_fn = _import_storage()
    return [str(p) for p in default_roots_fn()] + ws_roots


def _extract_read_metrics(data: dict[str, Any], default_limit: int) -> tuple[int, int, float, int]:
    content = str(data.get("content") or "")
    chars = data.get("char_count")
    if chars is None:
        chars = data.get("chars")
    if chars is None:
        chars = len(content)
    chars = int(chars)

    limit = data.get("char_limit")
    if limit is None:
        limit = data.get("limit")
    if limit is None:
        limit = data.get("max_chars")
    if limit is None:
        limit = default_limit
    limit = int(limit)

    pct = data.get("usage_pct")
    if pct is None:
        pct = data.get("percent")
    if pct is None:
        pct = data.get("usage_percent")
    if pct is None:
        pct = round((chars / limit) * 100.0, 1) if limit > 0 else 0.0
    else:
        pct = round(float(pct), 1)

    entries = data.get("entries")
    if isinstance(entries, list):
        entry_count = len(entries)
    else:
        entry_count = int(data.get("entry_count") or 0)

    return chars, limit, pct, entry_count


def _extract_audit_buckets(audit: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Normalize skill_audit output whether grouped by status or returned as a flat list."""
    active: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    archive: list[dict[str, Any]] = []
    never_used: list[dict[str, Any]] = []

    if not isinstance(audit, dict):
        return active, stale, archive, never_used

    if any(k in audit for k in ("active", "stale", "archive_candidate", "archive_candidates", "never_used")):
        active = list(audit.get("active") or [])
        stale = list(audit.get("stale") or [])
        archive = list(audit.get("archive_candidate") or audit.get("archive_candidates") or [])
        never_used = list(audit.get("never_used") or [])
        return active, stale, archive, never_used

    skills = audit.get("skills")
    if isinstance(skills, list):
        for item in skills:
            if not isinstance(item, dict):
                continue
            st = str(item.get("status") or "").lower()
            if st == "active":
                active.append(item)
            elif st == "stale":
                stale.append(item)
            elif st in ("archive_candidate", "archive"):
                archive.append(item)
            elif st == "never_used":
                never_used.append(item)
    return active, stale, archive, never_used


def render_status_markdown(
    store: Any,
    db: Any,
    workspace_path: str | None = None,
) -> str:
    """Render a visual Markdown dashboard of Hagemi Memory state."""
    cfg_mod, _, _, _ = _import_storage()
    data_dir = Path(getattr(store, "data_dir", None) or getattr(db, "data_dir", None) or cfg_mod.get_data_dir())
    cfg = cfg_mod.load_config(data_dir)

    user_read = store.read("user")
    mem_read = store.read("memory")
    proj_read = store.read("project", workspace_path=workspace_path) if workspace_path else None

    u_chars, u_lim, u_pct, u_cnt = _extract_read_metrics(user_read, cfg.user_char_limit)
    m_chars, m_lim, m_pct, m_cnt = _extract_read_metrics(mem_read, cfg.memory_char_limit)

    stats = db.get_stats(workspace_path=workspace_path) if hasattr(db, "get_stats") else {}
    pending = db.review_queue_list(status="pending", limit=10)
    revisions = db.list_revisions(limit=5)
    skill_roots = discover_skill_roots(workspace_path)
    audit = db.skill_audit(
        skill_roots=skill_roots or None,
        stale_days=cfg.skill_stale_days,
        archive_days=cfg.skill_archive_days,
    )
    active_sk, stale_sk, archive_sk, never_sk = _extract_audit_buckets(audit)

    lines: list[str] = [
        "# Hagemi Memory Status",
        "",
        f"- **Data Directory**: `{data_dir}`",
    ]
    if workspace_path:
        ws_id = cfg_mod.workspace_id(workspace_path)
        lines.append(f"- **Workspace**: `{workspace_path}` (`{ws_id}`)")

    lines.extend([
        "",
        "## Curated Memory Capacity",
        "",
        "| Layer | Fill | Usage | Entries |",
        "| :--- | :--- | :--- | ---: |",
        f"| `USER.md` (`user`) | `{render_fill_bar(u_chars, u_lim)}` | {u_chars} / {u_lim} chars ({u_pct:.1f}%) | {u_cnt} |",
        f"| `MEMORY.md` (`memory`) | `{render_fill_bar(m_chars, m_lim)}` | {m_chars} / {m_lim} chars ({m_pct:.1f}%) | {m_cnt} |",
    ])

    if proj_read is not None:
        p_chars, p_lim, p_pct, p_cnt = _extract_read_metrics(proj_read, cfg.project_char_limit)
        lines.append(
            f"| `PROJECT.md` (`project`) | `{render_fill_bar(p_chars, p_lim)}` | {p_chars} / {p_lim} chars ({p_pct:.1f}%) | {p_cnt} |"
        )

    user_rule = (
        store.user_rule_status()
        if hasattr(store, "user_rule_status")
        else {"pin_enabled": bool(getattr(cfg, "pin_user_to_rules", True)), "active": False}
    )
    if user_rule.get("active"):
        pin_desc = "`pinned` (active in `rules/USER_PROFILE.local.md` -> `<user_rules>` top priority)"
    elif user_rule.get("pin_enabled"):
        if u_cnt == 0:
            pin_desc = "`enabled` (idle — `USER.md` is empty)"
        else:
            pin_desc = "`enabled` (fallback to `SessionStart` snapshot — local rule not synced or isolated)"
    else:
        pin_desc = "`off` (injected via `SessionStart` snapshot)"
    lines.extend([
        "",
        f"- **USER.md `<user_rules>` Pinning**: {pin_desc}",
    ])

    warnings: list[str] = []
    if u_pct >= 85.0:
        warnings.append(f"`user` is at {u_pct:.1f}% — consider compressing entries.")
    if m_pct >= 85.0:
        warnings.append(f"`memory` is at {m_pct:.1f}% — offload detailed notes to Vault via `vault_save`.")
    if proj_read is not None:
        p_chars, p_lim, p_pct, _ = _extract_read_metrics(proj_read, cfg.project_char_limit)
        if p_pct >= 85.0:
            warnings.append(f"`project` is at {p_pct:.1f}% — offload detailed notes to Vault via `vault_save`.")
    if warnings:
        lines.append("")
        for w in warnings:
            lines.append(f"> Warning: {w}")

    sessions_cnt = stats.get("sessions_count", stats.get("sessions", 0))
    messages_cnt = stats.get("messages_count", stats.get("messages", 0))
    vault_cnt = stats.get("vault_count", stats.get("vault", 0))
    revs_cnt = stats.get("revisions_count", stats.get("revisions", 0))
    skills_cnt = stats.get(
        "skills_tracked_count",
        stats.get("skills_tracked", len(active_sk) + len(stale_sk) + len(archive_sk)),
    )
    pending_cnt = stats.get("pending_reviews_count", len(pending))
    pending_cand_cnt = int(stats.get("pending_candidates_count", 0))
    ar_runs_cnt = int(stats.get("auto_review_runs_count", 0))

    lines.extend([
        "",
        "## Index & Store Overview",
        "",
        f"- **Indexed Sessions**: {sessions_cnt} ({messages_cnt} messages)",
        f"- **Overflow Vault Notes**: {vault_cnt}",
        f"- **Memory Revisions**: {revs_cnt}",
        f"- **Pending Review Queue**: {pending_cnt}",
        f"- **Pending Review Candidates**: {pending_cand_cnt}",
        f"- **Skills**: {len(active_sk)} active · {len(stale_sk)} stale (>{cfg.skill_stale_days}d) · {len(archive_sk)} archive candidates (>{cfg.skill_archive_days}d) · {len(never_sk)} never used (tracked: {skills_cnt})",
    ])

    # Auto-Review telemetry section
    ar = cfg.auto_review
    ar_state = "active" if ar.is_active() else "inactive"
    if ar.mode == "llm_api":
        ar_mode_label = f"`llm_api` ({ar.provider} · `{ar.effective_model()}`)"
    else:
        ar_mode_label = f"`{ar.mode}`"
    apply_label = "direct write (`auto_apply=true`)" if ar.auto_apply else "review candidates (`auto_apply=false`)"
    lines.extend([
        "",
        "## Automatic Background Review",
        "",
        f"- **Status**: `{ar_state}` · Mode: {ar_mode_label}",
        f"- **Write Policy**: {apply_label} · Trigger: >= {ar.min_new_turns} turn(s), cooldown {ar.cooldown_sec}s",
        f"- **Activity**: {ar_runs_cnt} run(s) recorded · {pending_cand_cnt} pending candidate(s)",
    ])

    vec_stats = (
        stats.get("vector")
        if isinstance(stats.get("vector"), dict)
        else (db.get_vector_stats(cfg) if hasattr(db, "get_vector_stats") else {})
    )
    vec_mode = str(vec_stats.get("mode") or cfg.semantic.mode or "off")
    vec_model = str(vec_stats.get("effective_model") or cfg.semantic.effective_model() or "")
    vec_mkey = str(vec_stats.get("model_key") or cfg.semantic.model_key() or "")
    v_vecs = int(vec_stats.get("vault_vectors", 0))
    v_tot = int(vec_stats.get("vault_total", vault_cnt))
    s_vecs = int(vec_stats.get("session_vectors", 0))
    s_tot = int(vec_stats.get("session_messages_total", messages_cnt))
    t_vecs = int(vec_stats.get("total_vectors", v_vecs + s_vecs))

    mode_label = (
        "`off` (FTS5 only)"
        if vec_mode == "off"
        else f"`{vec_mode}` · model `{vec_model}` (`{vec_mkey}`)"
    )
    lines.extend([
        "",
        "## Semantic Vector Layer",
        "",
        f"- **Mode**: {mode_label}",
        f"- **Indexed Vectors**: {t_vecs} total (Vault: {v_vecs}/{v_tot} · Session messages: {s_vecs}/{s_tot})",
    ])

    if stale_sk or archive_sk:
        lines.extend(["", "## Stale & Archive-Candidate Skills", ""])
        for item in archive_sk:
            name = item.get("skill_name") or item.get("name") or "unknown"
            last_used = item.get("last_used_at") or "never"
            lines.append(f"- `[archive_candidate]` **{name}** (last used: {last_used})")
        for item in stale_sk:
            name = item.get("skill_name") or item.get("name") or "unknown"
            last_used = item.get("last_used_at") or "never"
            lines.append(f"- `[stale]` **{name}** (last used: {last_used})")

    lines.extend(["", "## Pending Reviews", ""])
    if not pending:
        lines.append("_No pending conversations in the review queue._")
    else:
        for item in pending:
            cid = item.get("conversation_id", "")
            ws = item.get("workspace_path") or "(global)"
            turns = item.get("new_turns", 0)
            queued = item.get("queued_at", "")
            lines.append(f"- `{cid}` — {turns} new turn(s), workspace `{ws}`, queued {queued}")

    lines.extend(["", "## Recent Revisions", ""])
    if not revisions:
        lines.append("_No memory revisions recorded yet._")
    else:
        for rev in revisions:
            rid = rev.get("id")
            target = rev.get("target", "")
            reason = rev.get("reason") or "(no reason)"
            created = rev.get("created_at", "")
            lines.append(f"- `#{rid}` `{target}` — {reason} ({created})")

    return "\n".join(lines) + "\n"


def render_digest_markdown(
    store: Any,
    db: Any,
    limit: int = 10,
    workspace_path: str | None = None,
) -> str:
    """Render a background-review Markdown digest suitable for /automation or manual review."""
    cfg_mod, _, _, _ = _import_storage()
    data_dir = Path(getattr(store, "data_dir", None) or getattr(db, "data_dir", None) or cfg_mod.get_data_dir())
    cfg = cfg_mod.load_config(data_dir)

    user_read = store.read("user")
    mem_read = store.read("memory")
    u_chars, u_lim, u_pct, u_cnt = _extract_read_metrics(user_read, cfg.user_char_limit)
    m_chars, m_lim, m_pct, m_cnt = _extract_read_metrics(mem_read, cfg.memory_char_limit)

    pending = db.review_queue_list(status="pending", limit=limit)
    candidates = db.candidate_list(status="pending", limit=20) if hasattr(db, "candidate_list") else []
    skill_roots = discover_skill_roots(workspace_path)
    audit = db.skill_audit(
        skill_roots=skill_roots or None,
        stale_days=cfg.skill_stale_days,
        archive_days=cfg.skill_archive_days,
    )
    active_sk, stale_sk, archive_sk, never_sk = _extract_audit_buckets(audit)

    lines: list[str] = [
        "# Hagemi Memory — Background Review Digest",
        "",
        "## Curated Memory Fill",
        "",
        f"- `USER.md`: `{render_fill_bar(u_chars, u_lim)}` {u_chars}/{u_lim} chars ({u_pct:.1f}%, {u_cnt} entries)",
        f"- `MEMORY.md`: `{render_fill_bar(m_chars, m_lim)}` {m_chars}/{m_lim} chars ({m_pct:.1f}%, {m_cnt} entries)",
    ]
    if workspace_path:
        proj_read = store.read("project", workspace_path=workspace_path)
        p_chars, p_lim, p_pct, p_cnt = _extract_read_metrics(proj_read, cfg.project_char_limit)
        lines.append(
            f"- `PROJECT.md` (`{workspace_path}`): `{render_fill_bar(p_chars, p_lim)}` {p_chars}/{p_lim} chars ({p_pct:.1f}%, {p_cnt} entries)"
        )

    if candidates:
        lines.extend(["", f"## Pending Auto-Review Candidates ({len(candidates)})", ""])
        for cand in candidates:
            cid = cand.get("id")
            tgt = cand.get("target", "")
            conf = int(round(float(cand.get("confidence", 0.8)) * 100))
            snippet = " ".join(str(cand.get("content") or "").split())[:180]
            lines.append(f"- `#{cid}` `[{tgt}]` ({conf}%): {snippet}")

    lines.extend([
        "",
        f"## Pending Conversations ({len(pending)})",
        "",
    ])

    if not pending:
        lines.append("_All indexed conversations have been reviewed. Nothing pending._")
    else:
        for item in pending:
            cid = str(item.get("conversation_id") or "")
            ws = item.get("workspace_path") or "(unknown workspace)"
            turns = item.get("new_turns", 0)
            queued = item.get("queued_at", "")
            lines.append(f"### Conversation `{cid}`")
            lines.append(f"- **Workspace**: `{ws}`")
            lines.append(f"- **New Turns**: {turns} | **Queued**: {queued}")

            session = db.session_get(cid, max_turns=6) if cid else {}
            messages = session.get("messages") if isinstance(session, dict) else None
            if isinstance(messages, list) and messages:
                lines.append("- **Recent Excerpts**:")
                for msg in messages[-6:]:
                    role = str(msg.get("role") or "unknown")
                    content = " ".join(str(msg.get("content") or "").split())
                    if len(content) > 220:
                        content = content[:217] + "..."
                    lines.append(f"  - `{role}`: {content}")
            lines.append("")

    lines.extend([
        "## Skill Hygiene",
        "",
        f"- Active: {len(active_sk)} | Stale (>{cfg.skill_stale_days}d): {len(stale_sk)} | Archive Candidates (>{cfg.skill_archive_days}d): {len(archive_sk)} | Never Used: {len(never_sk)}",
    ])
    for item in archive_sk:
        name = item.get("skill_name") or item.get("name") or "unknown"
        lines.append(f"  - Archive candidate: `{name}` (last used: {item.get('last_used_at') or 'never'})")
    for item in stale_sk:
        name = item.get("skill_name") or item.get("name") or "unknown"
        lines.append(f"  - Stale: `{name}` (last used: {item.get('last_used_at') or 'never'})")

    lines.extend([
        "",
        "## Suggested Review Workflow",
        "",
        "1. Run `auto_review_run()` or inspect pending sessions with `session_get(conversation_id)`.",
        "2. Accept or dismiss candidates via `review_queue(action=\"candidates\"|\"accept\"|\"dismiss\")`, or write directly via `memory_add` / `vault_save`.",
        "3. Compress or offload entries if any curated layer exceeds 85% capacity.",
        "4. Mark processed sessions via `review_queue(action=\"mark\", conversation_id=..., summary=...)`.",
    ])

    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="review_runner.py",
        description="Hagemi Memory CLI runner for status, review digests, automatic review, Hermes migration, and indexing.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show Hagemi Memory Markdown status dashboard.")
    p_status.add_argument("--workspace", default=None, help="Optional workspace path.")

    p_digest = sub.add_parser("digest", help="Render Markdown digest of pending review queue, candidates, and stale skills.")
    p_digest.add_argument("--limit", type=int, default=10, help="Max pending conversations to include.")
    p_digest.add_argument("--workspace", default=None, help="Optional workspace path.")

    p_auto = sub.add_parser("auto-review", help="Run automatic memory recognition & summarization on pending or specified conversation.")
    p_auto.add_argument("--conversation", default=None, help="Optional conversation ID.")
    p_auto.add_argument("--workspace", default="", help="Optional workspace path.")
    p_auto.add_argument("--dry-run", action="store_true", help="Extract without persisting changes.")
    p_auto.add_argument("--force", action="store_true", help="Ignore cooldown and disabled flags.")

    p_import = sub.add_parser("import", help="Import Hermes Agent memories (USER.md, MEMORY.md, .hermes.md).")
    p_import.add_argument("--source", default=None, help="Optional source directory (defaults to $HERMES_HOME / ~/.hermes/memories).")
    p_import.add_argument("--workspace", default=None, help="Optional workspace path (for .hermes.md).")

    p_export = sub.add_parser("export", help="Export Hagemi Memory back to Hermes Agent Markdown format.")
    p_export.add_argument("--dest", required=True, help="Destination directory for exported files.")
    p_export.add_argument("--workspace", default=None, help="Optional workspace path (to export PROJECT.md).")

    p_index = sub.add_parser("index", help="Incrementally index an Antigravity transcript.jsonl file.")
    p_index.add_argument("--conversation", required=True, help="Conversation ID.")
    p_index.add_argument("--transcript", required=True, help="Path to transcript.jsonl.")
    p_index.add_argument("--workspace", default="", help="Optional workspace path.")
    p_index.add_argument("--model", default="", help="Optional model name.")

    p_reindex = sub.add_parser("reindex", help="Batch-compute semantic embedding vectors for Vault and/or sessions.")
    p_reindex.add_argument(
        "--scope",
        choices=("all", "vault", "sessions"),
        default="all",
        help="Items to embed (default: all).",
    )
    p_reindex.add_argument("--limit", type=int, default=200, help="Maximum items to process (default: 200).")
    p_reindex.add_argument("--force", action="store_true", help="Recompute vectors even when content_hash is unchanged.")

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    _, MemoryDB, MemoryStore, _ = _import_storage()
    db = MemoryDB()
    store = MemoryStore(db=db)
    try:
        if args.command == "status":
            sys.stdout.write(render_status_markdown(store, db, workspace_path=args.workspace))
            return 0
        if args.command == "digest":
            sys.stdout.write(
                render_digest_markdown(store, db, limit=max(1, args.limit), workspace_path=args.workspace)
            )
            return 0
        if args.command == "auto-review":
            run_auto_review = _import_auto_review()
            res = run_auto_review(
                conversation_id=args.conversation,
                workspace_path=args.workspace,
                data_dir=db.data_dir,
                dry_run=bool(args.dry_run),
                force=bool(args.force),
            )
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0 if res.get("ok", False) else 1
        if args.command == "import":
            res = store.import_hermes(source_dir=args.source, workspace_path=args.workspace)
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0 if res.get("ok", True) else 1
        if args.command == "export":
            res = store.export_hermes(dest_dir=args.dest, workspace_path=args.workspace)
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0 if res.get("ok", True) else 1
        if args.command == "index":
            res = db.index_transcript(
                args.conversation,
                args.transcript,
                workspace_path=args.workspace,
                model_name=args.model,
            )
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0 if res.get("ok", True) else 1
        if args.command == "reindex":
            res = db.semantic_reindex(
                scope=args.scope,
                limit=max(1, args.limit),
                force=bool(args.force),
            )
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0 if res.get("ok", False) else 1
        parser.error(f"Unknown command: {args.command}")
        return 2
    finally:
        if hasattr(db, "close"):
            try:
                db.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
