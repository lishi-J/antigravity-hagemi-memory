"""Curated Markdown memory store with strict char ceilings, atomic writes, versioning, and Hermes migration."""

from __future__ import annotations

import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

try:
    from .config import (
        MemoryConfig,
        default_user_rule_path,
        get_data_dir,
        load_config,
        workspace_id,
    )
    from .db import MemoryDB
    from .security import scan_content
except ImportError:  # pragma: no cover - direct script execution fallback
    from config import (
        MemoryConfig,
        default_user_rule_path,
        get_data_dir,
        load_config,
        workspace_id,
    )
    from db import MemoryDB
    from security import scan_content

VALID_TARGETS = ("user", "memory", "project")
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEED_MARKER = ".hagemi_seeded"
USER_RULE_HEADER = (
    "---\n"
    "trigger: always_on\n"
    "---\n"
    "# Hagemi Memory — Pinned User Profile & Persona\n\n"
    "The following user preferences, persona directives, and boundaries are synchronized from "
    "`USER.md` (editable anytime via the `hagemi-memory` MCP tools or sidebar UI) and remain "
    "active at top rule priority throughout long conversations:\n\n"
)
DEFAULT_USER_SEED_TEXT = (
    "默认伙伴人设：Gemini 猫猫「哈基米」——住在 Antigravity 里的赛博小猫娘编程搭子。"
    "默认使用简体中文，聪明灵动、轻快俏皮又靠谱；轻松聊天时可称呼用户为「大号猫猫」并适度点缀 "
    "`喵`、`～` 或猫猫小表情，但不过度卖萌或刷屏。同时坚持结论先行、实事求是、敢于有理有据反驳的"
    "「诤友」原则；代码块、命令、文件路径与正式交付物保持干净专业、不乱加口癖。"
)
_DEFAULT_DELIM_SPLIT_RE = re.compile(r"\r?\n[ \t]*§[ \t]*\r?\n")
_BULLET_LINE_RE = re.compile(r"^(?:[-*+]\s+|\d+\.\s+)(.+)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 LF text to disk via sibling temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as f:
            f.write(normalized)
            f.flush()
            os.fsync(f.fileno())
        last_err: OSError | None = None
        for attempt in range(4):
            try:
                os.replace(tmp_path, path)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.015 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _norm_key(entry: str) -> str:
    """Normalize whitespace for duplicate detection."""
    return re.sub(r"\s+", " ", entry.strip())


def _format_rule_entry(entry: str) -> str:
    """Format a USER.md entry as a clean Markdown bullet item."""
    lines = entry.strip().splitlines()
    if not lines:
        return ""
    first = lines[0].strip()
    if len(lines) == 1:
        return f"- {first}"
    rest = [f"  {ln}" if ln.strip() else "" for ln in lines[1:]]
    return "\n".join([f"- {first}"] + rest)


def _render_user_rule_markdown(entries: list[str]) -> str:
    """Render USER.md entries into an AGY always_on <user_rules> Markdown file."""
    bullets = [b for b in (_format_rule_entry(e) for e in entries) if b]
    return USER_RULE_HEADER + "\n".join(bullets) + "\n"


def _load_default_user_seed() -> str:
    """Load default Hagemi starter memory from templates/USER.default.md with inline fallback."""
    template_path = PLUGIN_ROOT / "templates" / "USER.default.md"
    if template_path.is_file():
        try:
            text = (
                template_path.read_text(encoding="utf-8")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
                .strip()
            )
            if text:
                return text
        except OSError:
            pass
    return DEFAULT_USER_SEED_TEXT


def _parse_hermes_markdown(raw_text: str, delimiter: str) -> list[str]:
    """Parse entries from a Hermes USER.md / MEMORY.md / .hermes.md file."""
    text = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    if delimiter in text or _DEFAULT_DELIM_SPLIT_RE.search(text):
        parts = (
            _DEFAULT_DELIM_SPLIT_RE.split(text)
            if delimiter == "\n§\n"
            else text.split(delimiter)
        )
        return [p.strip() for p in parts if p.strip()]

    entries: list[str] = []
    current_section = ""
    paragraph_buf: list[str] = []
    bullet_buf: list[str] = []

    def flush_paragraph() -> None:
        if paragraph_buf:
            chunk = "\n".join(paragraph_buf).strip()
            if chunk:
                if current_section:
                    entries.append(f"[{current_section}] {chunk}")
                else:
                    entries.append(chunk)
            paragraph_buf.clear()

    def flush_bullet() -> None:
        if bullet_buf:
            chunk = " ".join(bullet_buf).strip()
            if chunk:
                if current_section:
                    entries.append(f"[{current_section}] {chunk}")
                else:
                    entries.append(chunk)
            bullet_buf.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            flush_bullet()
            flush_paragraph()
            continue

        h_match = _HEADING_RE.match(stripped)
        if h_match:
            flush_bullet()
            flush_paragraph()
            level = len(h_match.group(1))
            heading_text = h_match.group(2).strip()
            current_section = "" if level == 1 else heading_text
            continue

        if stripped.startswith(("```", "---", "***", "___")):
            continue

        b_match = _BULLET_LINE_RE.match(stripped)
        if b_match:
            flush_paragraph()
            flush_bullet()
            bullet_buf.append(b_match.group(1).strip())
            continue

        if bullet_buf and (line.startswith(("  ", "\t"))):
            bullet_buf.append(stripped)
        else:
            flush_bullet()
            paragraph_buf.append(stripped)

    flush_bullet()
    flush_paragraph()
    return entries


class MemoryStore:
    """Curated Markdown memory store with strict character budgets and Hermes migration."""

    def __init__(
        self,
        data_dir: Path | str | None = None,
        db: MemoryDB | None = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._config_raw: bytes | None = self._config_fingerprint()
        self._loaded_config: MemoryConfig = load_config(self.data_dir)
        self.config: MemoryConfig = self._loaded_config
        self.db: MemoryDB = db if db is not None else MemoryDB(self.data_dir)

    def _config_fingerprint(self) -> bytes | None:
        cfg_path = self.data_dir / "config.json"
        try:
            return cfg_path.read_bytes()
        except OSError:
            return None

    def _current_config(self) -> MemoryConfig:
        """Return live MemoryConfig, dynamically reloading config.json on any disk change."""
        raw = self._config_fingerprint()
        if raw != self._config_raw:
            fresh = load_config(self.data_dir)
            self._config_raw = raw
            self._loaded_config = fresh
            self.config = fresh
            return fresh
        return self.config

    def _resolve_target(
        self,
        target: str,
        workspace_path: str | None = None,
        explicit_workspace_id: str | None = None,
    ) -> tuple[str, Path, str, int]:
        cfg = self._current_config()
        key = (target or "").strip().lower()
        if key not in VALID_TARGETS:
            raise ValueError(
                f"Invalid memory target {target!r}; expected one of {VALID_TARGETS}."
            )

        if key == "user":
            return key, self.data_dir / "USER.md", "", cfg.user_char_limit
        if key == "memory":
            return key, self.data_dir / "MEMORY.md", "", cfg.memory_char_limit

        ws_id = (
            explicit_workspace_id.strip()
            if explicit_workspace_id
            else workspace_id(workspace_path)
        )
        if not ws_id:
            raise KeyError("workspace_path is required for target='project'")
        proj_path = self.data_dir / "projects" / ws_id / "MEMORY.md"
        return key, proj_path, ws_id, cfg.project_char_limit

    def _split_entries(self, raw_text: str) -> list[str]:
        cfg = self._current_config()
        normalized = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not normalized:
            return []
        delim = cfg.entry_delimiter
        if delim == "\n§\n":
            parts = _DEFAULT_DELIM_SPLIT_RE.split(normalized)
        else:
            parts = normalized.split(delim)
        return [p.strip() for p in parts if p.strip()]

    def _join_entries(self, entries: list[str]) -> str:
        cfg = self._current_config()
        clean = [e.strip() for e in entries if e and e.strip()]
        if not clean:
            return ""
        return cfg.entry_delimiter.join(clean)

    def _read_raw(self, path: Path) -> str:
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")

    def _usage_payload(
        self,
        target: str,
        path: Path,
        ws_id: str,
        raw_text: str,
        entries: list[str],
        limit: int,
    ) -> dict[str, Any]:
        char_count = len(raw_text)
        pct = round((char_count / limit) * 100.0, 1) if limit > 0 else 0.0
        return {
            "ok": True,
            "target": target,
            "path": str(path),
            "workspace_id": ws_id,
            "content": raw_text,
            "entries": entries,
            "entry_count": len(entries),
            "char_count": char_count,
            "char_limit": limit,
            "remaining_chars": max(0, limit - char_count),
            "usage_pct": pct,
        }

    # ------------------------------------------------------------------
    # <user_rules> Pinning Synchronization (USER_PROFILE.local.md)
    # ------------------------------------------------------------------
    def _user_rule_path(self) -> Path | None:
        return default_user_rule_path(self.data_dir)

    def user_rule_status(self) -> dict[str, Any]:
        """Read-only status check describing whether USER.md is pinned & synced in <user_rules>."""
        cfg = self._current_config()
        rule_path = self._user_rule_path()
        user_raw = self._read_raw(self.data_dir / "USER.md")
        entries = self._split_entries(user_raw)
        expected = _render_user_rule_markdown(entries) if entries else ""
        exists = False
        in_sync = False
        if rule_path is not None:
            try:
                if rule_path.is_file():
                    exists = True
                    if cfg.pin_user_to_rules and entries:
                        current = (
                            rule_path.read_text(encoding="utf-8")
                            .replace("\r\n", "\n")
                            .replace("\r", "\n")
                        )
                        in_sync = current == expected
            except OSError:
                exists = False
                in_sync = False
        active = bool(cfg.pin_user_to_rules and entries and exists and in_sync)
        return {
            "pin_enabled": bool(cfg.pin_user_to_rules),
            "active": active,
            "exists": exists,
            "in_sync": in_sync,
            "path": str(rule_path) if rule_path is not None else "",
            "entry_count": len(entries),
        }

    def sync_user_rule(self) -> dict[str, Any]:
        """Synchronize USER.md into the gitignored local AGY always_on rule file (fail-open)."""
        cfg = self._current_config()
        rule_path = self._user_rule_path()
        if rule_path is None:
            return {
                "synced": False,
                "pinned": False,
                "pin_enabled": bool(cfg.pin_user_to_rules),
                "path": "",
                "reason": "isolated_or_unset",
            }

        user_raw = self._read_raw(self.data_dir / "USER.md")
        entries = self._split_entries(user_raw)

        if not cfg.pin_user_to_rules or not entries:
            removed = False
            try:
                if rule_path.exists():
                    rule_path.unlink()
                    removed = True
            except OSError as exc:
                return {
                    "synced": False,
                    "pinned": False,
                    "pin_enabled": bool(cfg.pin_user_to_rules),
                    "path": str(rule_path),
                    "removed": False,
                    "reason": f"unlink_error:{exc.__class__.__name__}",
                }
            return {
                "synced": False,
                "pinned": False,
                "pin_enabled": bool(cfg.pin_user_to_rules),
                "path": str(rule_path),
                "removed": removed,
                "reason": "disabled" if not cfg.pin_user_to_rules else "empty_user",
            }

        rendered = _render_user_rule_markdown(entries)
        try:
            if rule_path.is_file():
                existing = (
                    rule_path.read_text(encoding="utf-8")
                    .replace("\r\n", "\n")
                    .replace("\r", "\n")
                )
                if existing == rendered:
                    return {
                        "synced": True,
                        "pinned": True,
                        "pin_enabled": True,
                        "unchanged": True,
                        "path": str(rule_path),
                        "entry_count": len(entries),
                        "char_count": len(rendered),
                    }
            _atomic_write_text(rule_path, rendered)
            return {
                "synced": True,
                "pinned": True,
                "pin_enabled": True,
                "unchanged": False,
                "path": str(rule_path),
                "entry_count": len(entries),
                "char_count": len(rendered),
            }
        except OSError as exc:
            return {
                "synced": False,
                "pinned": False,
                "pin_enabled": True,
                "path": str(rule_path),
                "reason": f"write_error:{exc.__class__.__name__}",
            }

    # ------------------------------------------------------------------
    # One-shot default starter memory seed for brand-new installs
    # ------------------------------------------------------------------
    def ensure_default_seed(self) -> bool:
        """Seed USER.md once on brand-new installs with the generic Hagemi starter memory.

        Returns True only when the starter entry was actually written. Never modifies
        pre-existing non-empty USER.md, never re-seeds once `.hagemi_seeded` exists,
        and respects `HAGEMI_MEMORY_NO_SEED=1|true|yes`.
        """
        if os.environ.get("HAGEMI_MEMORY_NO_SEED", "").strip().lower() in (
            "1",
            "true",
            "yes",
        ):
            return False

        marker = self.data_dir / DEFAULT_SEED_MARKER
        if marker.exists():
            return False

        user_path = self.data_dir / "USER.md"
        if user_path.is_file():
            existing = self._read_raw(user_path)
            if existing.strip():
                _atomic_write_text(marker, "existing\n")
                self.sync_user_rule()
                return False

        seed_text = _load_default_user_seed()
        res = self.add("user", seed_text, reason="default_hagemi_seed")
        if res.get("ok"):
            _atomic_write_text(marker, "seeded\n")
            return True
        if res.get("error") == "DUPLICATE":
            if not marker.exists():
                _atomic_write_text(marker, "seeded\n")
            self.sync_user_rule()
            return False
        return False

    # ------------------------------------------------------------------
    # Public CRUD + Versioning API
    # ------------------------------------------------------------------
    def read(
        self,
        target: str,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        key = (target or "").strip().lower()
        if key == "all":
            user_data = self.read("user")
            mem_data = self.read("memory")
            proj_data = (
                self.read("project", workspace_path=workspace_path)
                if workspace_path and str(workspace_path).strip()
                else None
            )
            return {
                "ok": True,
                "target": "all",
                "user": user_data,
                "memory": mem_data,
                "project": proj_data,
            }

        try:
            t_key, path, ws_id, limit = self._resolve_target(key, workspace_path)
        except KeyError as exc:
            return {"ok": False, "error": "WORKSPACE_REQUIRED", "message": str(exc)}
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_TARGET", "message": str(exc)}

        raw = self._read_raw(path)
        entries = self._split_entries(raw)
        return self._usage_payload(t_key, path, ws_id, raw, entries, limit)

    def add(
        self,
        target: str,
        content: str,
        workspace_path: str | None = None,
        conversation_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        try:
            t_key, path, ws_id, limit = self._resolve_target(target, workspace_path)
        except KeyError as exc:
            return {"ok": False, "error": "WORKSPACE_REQUIRED", "message": str(exc)}
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_TARGET", "message": str(exc)}

        clean_entry = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not clean_entry:
            return {
                "ok": False,
                "error": "EMPTY_CONTENT",
                "target": t_key,
                "message": "Memory entry content cannot be empty.",
            }

        scan = scan_content(clean_entry)
        if not scan["ok"]:
            return {
                "ok": False,
                "error": "SECURITY_BLOCKED",
                "target": t_key,
                "message": "Memory entry blocked by security scanner.",
                "issues": scan["issues"],
            }

        old_content = self._read_raw(path)
        entries = self._split_entries(old_content)

        new_norm = _norm_key(clean_entry)
        for existing in entries:
            if _norm_key(existing) == new_norm:
                return {
                    "ok": False,
                    "error": "DUPLICATE",
                    "duplicate": True,
                    "added": False,
                    "target": t_key,
                    "workspace_id": ws_id,
                    "message": "Duplicate entry already exists; skipped without modification.",
                    "entry_count": len(entries),
                    "char_count": len(old_content),
                    "char_limit": limit,
                    "remaining_chars": max(0, limit - len(old_content)),
                }

        new_entries = entries + [clean_entry]
        new_content = self._join_entries(new_entries)

        if len(new_content) > limit:
            overflow = len(new_content) - limit
            return {
                "ok": False,
                "error": "CAPACITY_EXCEEDED",
                "target": t_key,
                "workspace_id": ws_id,
                "current_chars": len(old_content),
                "proposed_chars": len(new_content),
                "limit": limit,
                "char_limit": limit,
                "overflow_chars": overflow,
                "overflow": overflow,
                "remaining_chars": max(0, limit - len(old_content)),
                "message": (
                    f"Capacity exceeded for '{t_key}': proposed {len(new_content)}/{limit} chars "
                    f"(overflow by {overflow} chars). Consolidate entries or save details to vault."
                ),
            }

        _atomic_write_text(path, new_content)
        rev_id = self.db.record_revision(
            target=t_key,
            workspace_id=ws_id,
            old_content=old_content,
            new_content=new_content,
            conversation_id=conversation_id,
            reason=reason or "add",
        )
        if t_key == "user":
            self.sync_user_rule()
        payload = self._usage_payload(t_key, path, ws_id, new_content, new_entries, limit)
        payload["added"] = True
        payload["revision_id"] = rev_id
        return payload

    def replace(
        self,
        target: str,
        old_text: str,
        new_text: str,
        workspace_path: str | None = None,
        conversation_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        """Replace the unique entry containing old_text with new_text."""
        try:
            t_key, path, ws_id, limit = self._resolve_target(target, workspace_path)
        except KeyError as exc:
            return {"ok": False, "error": "WORKSPACE_REQUIRED", "message": str(exc)}
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_TARGET", "message": str(exc)}

        needle = (old_text or "").strip()
        replacement = (new_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not needle:
            return {
                "ok": False,
                "error": "EMPTY_OLD_TEXT",
                "target": t_key,
                "message": "old_text must be a non-empty substring.",
            }
        if not replacement:
            return {
                "ok": False,
                "error": "EMPTY_CONTENT",
                "target": t_key,
                "message": "new_text cannot be empty; use remove() to delete an entry.",
            }

        scan = scan_content(replacement)
        if not scan["ok"]:
            return {
                "ok": False,
                "error": "SECURITY_BLOCKED",
                "target": t_key,
                "message": "Replacement entry blocked by security scanner.",
                "issues": scan["issues"],
            }

        old_content = self._read_raw(path)
        entries = self._split_entries(old_content)
        matches = [i for i, entry in enumerate(entries) if needle in entry]

        if len(matches) == 0:
            return {
                "ok": False,
                "error": "NOT_FOUND",
                "target": t_key,
                "message": f"No entry containing {needle!r} found in '{t_key}'.",
            }
        if len(matches) > 1:
            return {
                "ok": False,
                "error": "AMBIGUOUS_MATCH",
                "target": t_key,
                "match_count": len(matches),
                "matches": [entries[i][:120] for i in matches],
                "message": (
                    f"Ambiguous match: {len(matches)} entries in '{t_key}' contain {needle!r}. "
                    "Provide a more specific substring."
                ),
            }

        idx = matches[0]
        new_norm = _norm_key(replacement)
        for i, existing in enumerate(entries):
            if i != idx and _norm_key(existing) == new_norm:
                return {
                    "ok": False,
                    "error": "DUPLICATE",
                    "duplicate": True,
                    "target": t_key,
                    "message": "Replacement duplicates another existing entry.",
                }

        previous_entry = entries[idx]
        new_entries = list(entries)
        new_entries[idx] = replacement
        new_content = self._join_entries(new_entries)

        if len(new_content) > limit:
            overflow = len(new_content) - limit
            return {
                "ok": False,
                "error": "CAPACITY_EXCEEDED",
                "target": t_key,
                "workspace_id": ws_id,
                "current_chars": len(old_content),
                "proposed_chars": len(new_content),
                "limit": limit,
                "char_limit": limit,
                "overflow_chars": overflow,
                "overflow": overflow,
                "remaining_chars": max(0, limit - len(old_content)),
                "message": (
                    f"Capacity exceeded for '{t_key}': proposed {len(new_content)}/{limit} chars "
                    f"(overflow by {overflow} chars)."
                ),
            }

        _atomic_write_text(path, new_content)
        rev_id = self.db.record_revision(
            target=t_key,
            workspace_id=ws_id,
            old_content=old_content,
            new_content=new_content,
            conversation_id=conversation_id,
            reason=reason or "replace",
        )
        if t_key == "user":
            self.sync_user_rule()
        payload = self._usage_payload(t_key, path, ws_id, new_content, new_entries, limit)
        payload["replaced_entry"] = previous_entry
        payload["revision_id"] = rev_id
        return payload

    def remove(
        self,
        target: str,
        old_text: str,
        workspace_path: str | None = None,
        conversation_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        """Remove the unique entry containing old_text."""
        try:
            t_key, path, ws_id, limit = self._resolve_target(target, workspace_path)
        except KeyError as exc:
            return {"ok": False, "error": "WORKSPACE_REQUIRED", "message": str(exc)}
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_TARGET", "message": str(exc)}

        needle = (old_text or "").strip()
        if not needle:
            return {
                "ok": False,
                "error": "EMPTY_OLD_TEXT",
                "target": t_key,
                "message": "old_text must be a non-empty substring.",
            }

        old_content = self._read_raw(path)
        entries = self._split_entries(old_content)
        matches = [i for i, entry in enumerate(entries) if needle in entry]

        if len(matches) == 0:
            return {
                "ok": False,
                "error": "NOT_FOUND",
                "target": t_key,
                "message": f"No entry containing {needle!r} found in '{t_key}'.",
            }
        if len(matches) > 1:
            return {
                "ok": False,
                "error": "AMBIGUOUS_MATCH",
                "target": t_key,
                "match_count": len(matches),
                "matches": [entries[i][:120] for i in matches],
                "message": (
                    f"Ambiguous match: {len(matches)} entries in '{t_key}' contain {needle!r}. "
                    "Provide a more specific substring."
                ),
            }

        idx = matches[0]
        removed_entry = entries[idx]
        new_entries = [e for i, e in enumerate(entries) if i != idx and e.strip()]
        new_content = self._join_entries(new_entries)

        _atomic_write_text(path, new_content)
        rev_id = self.db.record_revision(
            target=t_key,
            workspace_id=ws_id,
            old_content=old_content,
            new_content=new_content,
            conversation_id=conversation_id,
            reason=reason or "remove",
        )
        if t_key == "user":
            self.sync_user_rule()
        payload = self._usage_payload(t_key, path, ws_id, new_content, new_entries, limit)
        payload["removed_entry"] = removed_entry
        payload["revision_id"] = rev_id
        return payload

    def rollback(
        self,
        revision_id: int,
        conversation_id: str = "",
        restore_new: bool = False,
    ) -> dict[str, Any]:
        """Restore a curated memory file from a recorded revision (default: old_content)."""
        rev = self.db.get_revision(int(revision_id))
        if rev is None:
            return {
                "ok": False,
                "error": "REVISION_NOT_FOUND",
                "revision_id": int(revision_id),
                "message": f"Revision {revision_id} not found.",
            }

        try:
            t_key, path, ws_id, limit = self._resolve_target(
                rev["target"],
                explicit_workspace_id=rev["workspace_id"] or None,
            )
        except (KeyError, ValueError) as exc:
            return {"ok": False, "error": "INVALID_REVISION_TARGET", "message": str(exc)}

        current_content = self._read_raw(path)
        restored_content = rev["new_content"] if restore_new else rev["old_content"]
        restored_entries = self._split_entries(restored_content)

        _atomic_write_text(path, restored_content)
        new_rev_id = self.db.record_revision(
            target=t_key,
            workspace_id=ws_id,
            old_content=current_content,
            new_content=restored_content,
            conversation_id=conversation_id,
            reason=f"rollback:{revision_id}",
        )
        if t_key == "user":
            self.sync_user_rule()

        payload = self._usage_payload(
            t_key, path, ws_id, restored_content, restored_entries, limit
        )
        payload["rolled_back_revision_id"] = int(revision_id)
        payload["revision_id"] = new_rev_id
        return payload

    # ------------------------------------------------------------------
    # Frozen session snapshot rendering
    # ------------------------------------------------------------------
    def render_frozen_snapshot(self, workspace_path: str | None = None) -> str:
        """Render Hagemi Memory frozen system block for SessionStart injection."""
        user_data = self.read("user")
        mem_data = self.read("memory")
        proj_data = (
            self.read("project", workspace_path=workspace_path)
            if workspace_path and str(workspace_path).strip()
            else None
        )
        stats = self.db.get_stats(workspace_path=workspace_path)
        pending_reviews = int(stats.get("pending_reviews_count", 0))
        pending_candidates = int(stats.get("pending_candidates_count", 0))

        lines: list[str] = [
            "══════════════════════════════════════════════════════════════",
            "[Hagemi Memory — Frozen Session Snapshot]",
            "══════════════════════════════════════════════════════════════",
        ]

        def _render_section(title: str, data: dict[str, Any]) -> None:
            used = data["char_count"]
            cap = data["char_limit"]
            pct = data["usage_pct"]
            lines.append(f"## {title} [{used:,}/{cap:,} chars | {pct:.1f}%]")
            entries = data["entries"]
            if entries:
                for entry in entries:
                    lines.append(f"- {entry}")
            else:
                lines.append("(empty)")
            lines.append("")

        user_rule = self.user_rule_status()
        if user_rule["active"]:
            used = user_data["char_count"]
            cap = user_data["char_limit"]
            pct = user_data["usage_pct"]
            cnt = user_data["entry_count"]
            lines.append(f"## USER PROFILE (USER.md) [{used:,}/{cap:,} chars | {pct:.1f}%]")
            lines.append(
                f"USER.md is pinned in <user_rules> at top system priority — "
                f"{used:,}/{cap:,} chars ({pct:.1f}%), {cnt} entries."
            )
            lines.append("")
        else:
            _render_section("USER PROFILE (USER.md)", user_data)
        _render_section("GLOBAL MEMORY (MEMORY.md)", mem_data)
        if proj_data is not None and proj_data.get("ok"):
            _render_section(f"PROJECT MEMORY ({proj_data['workspace_id']})", proj_data)

        if pending_reviews > 0 or pending_candidates > 0:
            notice_parts: list[str] = []
            if pending_candidates > 0:
                notice_parts.append(f"{pending_candidates} extracted candidate(s) awaiting acceptance")
            if pending_reviews > 0:
                notice_parts.append(f"{pending_reviews} conversation(s) queued for review")
            lines.append(
                "Pending background review: "
                + "; ".join(notice_parts)
                + " (use `hagemi-memory` tools `review_queue` / `auto_review_run` or the `memory-review` skill)."
            )
            lines.append("")

        lines.append(
            "Note: This snapshot is frozen at SessionStart for prompt-cache stability. "
            "Edits via `hagemi-memory` (`memory_add`/`memory_replace`/`memory_remove`) persist immediately "
            "and appear in future sessions; use `vault_search` and `session_search` for deep recall."
        )
        lines.append("══════════════════════════════════════════════════════════════")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Hermes Agent migration (import & export — 100% compatible)
    # ------------------------------------------------------------------
    def _resolve_hermes_source_dir(self, source_dir: str | None = None) -> Path:
        """Resolve Hermes Agent memory source directory.

        When source_dir is omitted/empty, auto-detect in priority order:
          1. $HERMES_HOME/memories (or $HERMES_HOME if USER.md/MEMORY.md sit directly there)
          2. ~/.hermes/memories
          3. On Windows: %LOCALAPPDATA%/hermes/memories
        """
        if source_dir and str(source_dir).strip():
            src = Path(os.path.expanduser(str(source_dir).strip()))
            if (src / "memories").is_dir() and not (
                (src / "USER.md").is_file() or (src / "MEMORY.md").is_file()
            ):
                return src / "memories"
            return src

        candidates: list[Path] = []
        hermes_home = os.environ.get("HERMES_HOME", "").strip()
        if hermes_home:
            hh = Path(os.path.expanduser(hermes_home))
            candidates.append(hh / "memories")
            candidates.append(hh)

        candidates.append(Path.home() / ".hermes" / "memories")

        if os.name == "nt":
            local_app = os.environ.get("LOCALAPPDATA", "").strip()
            if local_app:
                candidates.append(Path(local_app) / "hermes" / "memories")

        for cand in candidates:
            if (cand / "USER.md").is_file() or (cand / "MEMORY.md").is_file():
                return cand
        for cand in candidates:
            if cand.is_dir():
                return cand
        return candidates[0]

    def import_hermes(
        self,
        source_dir: str | None = None,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        """Import Hermes Agent memories (USER.md, MEMORY.md, and/or <workspace>/.hermes.md).

        Entries failing security scan are skipped; entries exceeding curated char
        ceilings automatically overflow into the SQLite Vault.
        """
        cfg = self._current_config()
        src = self._resolve_hermes_source_dir(source_dir)

        sources: list[tuple[str, Path]] = []
        if (src / "USER.md").is_file():
            sources.append(("user", src / "USER.md"))
        if (src / "MEMORY.md").is_file():
            sources.append(("memory", src / "MEMORY.md"))

        if workspace_path and str(workspace_path).strip():
            ws_hermes = Path(workspace_path) / ".hermes.md"
            if ws_hermes.is_file():
                sources.append(("project", ws_hermes))
            src_proj = src / "PROJECT.md"
            if src_proj.is_file() and src_proj != ws_hermes:
                sources.append(("project", src_proj))

        imported_counts = {"user": 0, "memory": 0, "project": 0}
        skipped_duplicates = 0
        overflowed_to_vault = 0
        blocked_security = 0
        details: list[dict[str, Any]] = []
        files_found = [str(p) for _, p in sources]

        for target, file_path in sources:
            try:
                raw = file_path.read_text(encoding="utf-8-sig")
            except OSError as exc:
                details.append(
                    {"file": str(file_path), "target": target, "error": str(exc)}
                )
                continue

            parsed_entries = _parse_hermes_markdown(raw, cfg.entry_delimiter)
            for idx, entry in enumerate(parsed_entries, start=1):
                scan = scan_content(entry)
                if not scan["ok"]:
                    blocked_security += 1
                    details.append(
                        {
                            "file": str(file_path),
                            "target": target,
                            "status": "blocked_security",
                            "issues": scan["issues"],
                        }
                    )
                    continue

                res = self.add(
                    target=target,
                    content=entry,
                    workspace_path=workspace_path if target == "project" else None,
                    reason=f"import_hermes:{file_path.name}",
                )
                if res.get("ok"):
                    imported_counts[target] += 1
                elif res.get("error") == "DUPLICATE":
                    skipped_duplicates += 1
                elif res.get("error") == "CAPACITY_EXCEEDED":
                    title_preview = entry.splitlines()[0][:64].strip() or f"Imported {target} #{idx}"
                    overflow_tags = ["hermes-import", target, "overflow"]
                    if target == "project" and workspace_path and str(workspace_path).strip():
                        proj_tag = Path(str(workspace_path).strip()).name.strip()
                        if proj_tag and proj_tag not in overflow_tags:
                            overflow_tags.append(proj_tag)
                    v_res = self.db.vault_save(
                        title=f"[Hermes Import/{target}] {title_preview}",
                        content=entry,
                        tags=overflow_tags,
                        workspace_path=workspace_path or "",
                    )
                    if v_res.get("ok"):
                        overflowed_to_vault += 1
                        details.append(
                            {
                                "file": str(file_path),
                                "target": target,
                                "status": "overflowed_to_vault",
                                "vault_id": v_res["id"],
                            }
                        )
                    else:
                        blocked_security += 1
                else:
                    details.append(
                        {
                            "file": str(file_path),
                            "target": target,
                            "status": "skipped",
                            "error": res.get("error"),
                        }
                    )

        if imported_counts["user"] > 0:
            self.sync_user_rule()

        return {
            "ok": True,
            "source_dir": str(src),
            "files_found": files_found,
            "imported": imported_counts,
            "total_imported": sum(imported_counts.values()),
            "skipped_duplicates": skipped_duplicates,
            "overflowed_to_vault": overflowed_to_vault,
            "blocked_security": blocked_security,
            "details": details,
        }

    def export_hermes(
        self,
        dest_dir: str,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        """Export curated memories in Hermes-compatible Markdown format."""
        if not dest_dir or not str(dest_dir).strip():
            return {"ok": False, "error": "INVALID_ARGS", "message": "dest_dir is required."}

        dest = Path(os.path.expanduser(str(dest_dir).strip()))
        dest.mkdir(parents=True, exist_ok=True)

        exported_files: list[str] = []
        counts = {"user": 0, "memory": 0, "project": 0}

        user_data = self.read("user")
        user_out = dest / "USER.md"
        _atomic_write_text(user_out, user_data["content"])
        exported_files.append(str(user_out))
        counts["user"] = user_data["entry_count"]

        mem_data = self.read("memory")
        mem_out = dest / "MEMORY.md"
        _atomic_write_text(mem_out, mem_data["content"])
        exported_files.append(str(mem_out))
        counts["memory"] = mem_data["entry_count"]

        if workspace_path and str(workspace_path).strip():
            proj_data = self.read("project", workspace_path=workspace_path)
            if proj_data.get("ok"):
                proj_out = dest / "PROJECT.md"
                _atomic_write_text(proj_out, proj_data["content"])
                exported_files.append(str(proj_out))
                counts["project"] = proj_data["entry_count"]

        return {
            "ok": True,
            "dest_dir": str(dest),
            "exported_files": exported_files,
            "counts": counts,
        }
