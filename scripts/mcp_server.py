#!/usr/bin/env python3
"""Zero-dependency Python stdlib MCP Stdio Server (JSON-RPC 2.0) for Hagemi Memory.

Exposes 22 tools across curated memory CRUD, revision rollback, overflow Vault,
Hybrid RRF session/vault recall, skill auditing, Hermes import/export, live limits,
semantic vector configuration, and automatic background memory review.

Supports both newline-delimited JSON-RPC (standard MCP stdio 2024-11-05 / 2025-03-26)
and Content-Length header framing, replying with matching framing over binary-clean
UTF-8 stdio.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent
for _p in (str(PLUGIN_ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from scripts import config as cfg_mod
    from scripts.auto_review import run_auto_review
    from scripts.db import MemoryDB
    from scripts.review_runner import discover_skill_roots, render_status_markdown
    from scripts.semantic import SemanticEngine
    from scripts.store import MemoryStore
except ImportError:
    import config as cfg_mod
    from auto_review import run_auto_review
    from db import MemoryDB
    from review_runner import discover_skill_roots, render_status_markdown
    from semantic import SemanticEngine
    from store import MemoryStore


SERVER_NAME = "hagemi-memory"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

# JSON-RPC 2.0 standard error codes
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "memory_read",
        "description": (
            "Read curated Hagemi Memory files (`user`, `memory`, `project`, or `all`). "
            "Returns entries, raw content, character count, capacity limit, and fill percentage."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["user", "memory", "project", "all"],
                    "description": "Which curated memory store to read.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Workspace root path (required when target is 'project', optional for 'all').",
                },
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_add",
        "description": (
            "Add a new concise durable entry to curated memory (`user`, `memory`, or `project`). "
            "Enforces security scanning, duplicate detection, and strict character ceilings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["user", "memory", "project"],
                    "description": "Target curated memory layer.",
                },
                "content": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Concise durable fact or preference to append.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Workspace root path (required when target is 'project').",
                },
                "reason": {
                    "type": "string",
                    "description": "Brief reason recorded in revision history.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Optional source conversation ID for revision traceability.",
                },
            },
            "required": ["target", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_replace",
        "description": (
            "Update an existing curated memory entry using a unique substring match (`old_text` -> `new_text`). "
            "Fails visibly on NOT_FOUND or AMBIGUOUS_MATCH."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["user", "memory", "project"],
                    "description": "Target curated memory layer.",
                },
                "old_text": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Unique substring identifying the entry or text to replace.",
                },
                "new_text": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Replacement text.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Workspace root path (required when target is 'project').",
                },
                "reason": {
                    "type": "string",
                    "description": "Brief reason recorded in revision history.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Optional source conversation ID.",
                },
            },
            "required": ["target", "old_text", "new_text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_remove",
        "description": (
            "Remove an outdated curated memory entry using a unique substring match (`old_text`). "
            "Fails visibly on NOT_FOUND or AMBIGUOUS_MATCH."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["user", "memory", "project"],
                    "description": "Target curated memory layer.",
                },
                "old_text": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Unique substring identifying the entry to remove.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Workspace root path (required when target is 'project').",
                },
                "reason": {
                    "type": "string",
                    "description": "Brief reason recorded in revision history.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Optional source conversation ID.",
                },
            },
            "required": ["target", "old_text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_history",
        "description": "List recent curated memory revisions for auditing or rollback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["user", "memory", "project"],
                    "description": "Optional filter by curated memory layer.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path filter (mainly for 'project' revisions).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                    "description": "Maximum number of revisions to return.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_rollback",
        "description": (
            "Roll back a curated memory file to the state prior to a specific `revision_id`, "
            "recording a new rollback revision for full auditability."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "revision_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Revision ID returned by memory_history.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Optional conversation ID performing the rollback.",
                },
            },
            "required": ["revision_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vault_save",
        "description": (
            "Save a detailed long-term technical note, architecture decision, or overflow entry "
            "into the FTS5-indexed Vault (scanned for prompt injection and secrets)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Short descriptive title for the vault note.",
                },
                "content": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Detailed note body (Markdown supported).",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional search tags.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path to scope/boost this note.",
                },
                "source_conversation_id": {
                    "type": "string",
                    "description": "Optional originating conversation ID.",
                },
                "confidence": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "default": 1.0,
                    "description": "Confidence score between 0.0 and 1.0.",
                },
            },
            "required": ["title", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vault_search",
        "description": (
            "Search the long-term overflow Vault using Hybrid RRF (CJK + English FTS5 + "
            "optional semantic vectors, with automatic FTS5 fallback)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Search query (supports Chinese, English, and mixed technical terms).",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional tag filters.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path to boost matching notes.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 10,
                    "description": "Maximum number of results.",
                },
                "search_mode": {
                    "type": "string",
                    "enum": ["hybrid", "fts", "semantic"],
                    "default": "hybrid",
                    "description": "Search mode: 'hybrid' (Weighted RRF with FTS5 fallback), 'fts' (FTS5 only), or 'semantic' (vectors only).",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vault_delete",
        "description": "Delete a note from the overflow Vault by its numeric `note_id`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Numeric ID of the vault note to delete.",
                },
            },
            "required": ["note_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "session_search",
        "description": (
            "Search past indexed Antigravity sessions using Hybrid RRF (CJK + English SQLite FTS5 BM25 "
            "+ optional semantic vectors) with recency decay and workspace boosting."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Search query (Chinese, English, symbols, or error identifiers).",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path to boost relevant sessions.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 8,
                    "description": "Maximum number of matching session snippets.",
                },
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional lookback window in days.",
                },
                "search_mode": {
                    "type": "string",
                    "enum": ["hybrid", "fts", "semantic"],
                    "default": "hybrid",
                    "description": "Search mode: 'hybrid' (Weighted RRF with FTS5 fallback), 'fts' (FTS5 only), or 'semantic' (vectors only).",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "session_get",
        "description": "Retrieve metadata and indexed conversation turns for a specific `conversation_id`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Conversation ID to inspect.",
                },
                "max_turns": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 30,
                    "description": "Maximum number of messages/turns to return.",
                },
            },
            "required": ["conversation_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "skill_audit",
        "description": (
            "Audit installed global, plugin, and workspace Antigravity skills, classifying each as "
            "`active`, `stale`, `archive_candidate`, or `never_used`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path to also scan workspace skills.",
                },
                "stale_days": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Days of inactivity before marking a skill stale (defaults to config).",
                },
                "archive_days": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Days of inactivity before recommending archival (defaults to config).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "skill_record_use",
        "description": "Manually record usage of an Antigravity skill for lifecycle curation metrics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_name": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Name of the skill that was used.",
                },
                "skill_path": {
                    "type": "string",
                    "description": "Optional absolute path to the skill's SKILL.md.",
                },
            },
            "required": ["skill_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_import",
        "description": (
            "Import existing Hermes Agent memories (auto-detecting $HERMES_HOME/memories, "
            "~/.hermes/memories, or %LOCALAPPDATA%/hermes/memories, plus <workspace>/.hermes.md), "
            "scanning for safety and overflowing excess entries to Vault."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_dir": {
                    "type": "string",
                    "description": "Optional source directory (auto-detects $HERMES_HOME/memories, ~/.hermes/memories, or Windows %LOCALAPPDATA%/hermes/memories when omitted).",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path to import .hermes.md into project memory.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_export",
        "description": "Export curated Hagemi Memory files back to Hermes Agent Markdown format.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dest_dir": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Destination directory for exported USER.md / MEMORY.md / PROJECT.md files.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path to include project memory export.",
                },
            },
            "required": ["dest_dir"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_status",
        "description": (
            "Render a visual Markdown dashboard of Hagemi Memory including capacity fill bars, "
            "indexed session/vault counts, auto-review status, vector stats, stale skills, "
            "pending review queue, and recent revisions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path to include project memory fill and workspace skills.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "review_queue",
        "description": (
            "Manage the background review queue and auto-extracted review candidates: "
            "list pending sessions (`action='list'`), mark a session reviewed (`action='mark'`), "
            "list extracted candidates (`action='candidates'`), or accept/dismiss a candidate "
            "(`action='accept'` / `action='dismiss'`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "mark", "candidates", "accept", "dismiss"],
                    "description": "Queue or candidate operation to perform.",
                },
                "status": {
                    "type": "string",
                    "description": "Filter status for 'list'/'candidates' (default 'pending') or target status for 'mark' (default 'reviewed').",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Conversation ID (required when action is 'mark').",
                },
                "candidate_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Review candidate ID (required when action is 'accept' or 'dismiss').",
                },
                "summary": {
                    "type": "string",
                    "description": "Optional concise summary recorded when marking a conversation.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                    "description": "Max items returned when action is 'list' or 'candidates'.",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_config",
        "description": (
            "Get or update Hagemi Memory runtime capacity limits (`user_char_limit`, `memory_char_limit`, "
            "`project_char_limit`), nudge interval, skill audit thresholds, and `pin_user_to_rules` "
            "(pinning USER.md into top-priority <user_rules> via gitignored rules/USER_PROFILE.local.md). "
            "Changes persist to config.json and take effect immediately without restarting."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get", "set"],
                    "default": "get",
                    "description": "Operation: 'get' current limits or 'set' updated limits (default 'get').",
                },
                "user_char_limit": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": 50000,
                    "description": "Character limit for USER.md (200..50000).",
                },
                "memory_char_limit": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": 50000,
                    "description": "Character limit for MEMORY.md (200..50000).",
                },
                "project_char_limit": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": 50000,
                    "description": "Character limit for per-workspace PROJECT.md (200..50000).",
                },
                "nudge_interval_turns": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "User turns between PreInvocation memory nudges (1..100).",
                },
                "skill_stale_days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 365,
                    "description": "Days of inactivity before marking a skill stale (1..365).",
                },
                "skill_archive_days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 730,
                    "description": "Days of inactivity before recommending skill archival (1..730).",
                },
                "pin_user_to_rules": {
                    "type": "boolean",
                    "description": "Pin USER.md into top-priority <user_rules> (gitignored rules/USER_PROFILE.local.md) for compaction-proof persona persistence.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "semantic_config",
        "description": (
            "Get, update, or test the optional Semantic Vector Layer configuration "
            "(`off`, `local_hash`, `ollama`, `openai`, `gemini`). Always returns masked public config "
            "and never exposes plaintext API keys."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get", "set", "test"],
                    "description": "Operation: 'get' current config, 'set' updates, or 'test' provider connectivity.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["off", "local_hash", "ollama", "openai", "gemini"],
                    "description": "Embedding provider mode.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional model override (defaults per provider when empty).",
                },
                "base_url": {
                    "type": "string",
                    "description": "Optional provider base URL override.",
                },
                "api_key": {
                    "type": "string",
                    "description": "Optional inline API key (prefer api_key_env; pass '***' or omit to keep existing key).",
                },
                "api_key_env": {
                    "type": "string",
                    "description": "Preferred environment variable name holding the provider API key.",
                },
                "dim": {
                    "type": "integer",
                    "minimum": 16,
                    "maximum": 4096,
                    "description": "Vector dimension for 'local_hash' mode (default 256).",
                },
                "timeout_sec": {
                    "type": "number",
                    "minimum": 0.2,
                    "maximum": 120.0,
                    "description": "HTTP timeout in seconds (default 8.0).",
                },
                "rrf_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "description": "Reciprocal Rank Fusion smoothing constant k (default 60).",
                },
                "fts_weight": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 10.0,
                    "description": "Relative weight for FTS5 ranks in Hybrid RRF (default 0.5).",
                },
                "semantic_weight": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 10.0,
                    "description": "Relative weight for semantic vector ranks in Hybrid RRF (default 0.5).",
                },
                "min_similarity": {
                    "type": "number",
                    "minimum": -1.0,
                    "maximum": 1.0,
                    "description": "Minimum cosine similarity threshold (default 0.18).",
                },
                "embed_on_save": {
                    "type": "boolean",
                    "description": "Best-effort embed new Vault notes immediately on vault_save (default true).",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "semantic_reindex",
        "description": (
            "Batch-compute semantic embedding vectors for Vault notes and/or indexed session messages "
            "using the currently configured semantic provider."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": ["all", "vault", "sessions"],
                    "default": "all",
                    "description": "Items to vectorize: 'all', 'vault', or 'sessions'.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5000,
                    "default": 200,
                    "description": "Maximum number of items to process in this run.",
                },
                "force": {
                    "type": "boolean",
                    "default": False,
                    "description": "Recompute vectors even when content_hash is unchanged.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "auto_review_config",
        "description": (
            "Get or update Automatic Background Memory Review configuration (`enabled`, `mode`: "
            "`off|heuristic|llm_api|agy_cli`, `provider`: `gemini|openai|ollama`, `model`, `base_url`, "
            "`api_key_env`, `api_key`, `auto_apply`, `min_new_turns`, `cooldown_sec`, `timeout_sec`, "
            "`max_messages`). Always returns masked public config and never exposes plaintext API keys."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get", "set"],
                    "default": "get",
                    "description": "Operation: 'get' current config or 'set' updates (default 'get').",
                },
                "enabled": {
                    "type": "boolean",
                    "description": "Enable automatic background review trigger on Stop hook.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["off", "heuristic", "llm_api", "agy_cli"],
                    "description": "Extraction backend mode.",
                },
                "provider": {
                    "type": "string",
                    "enum": ["gemini", "openai", "ollama"],
                    "description": "LLM API provider when mode is 'llm_api'.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional model override (defaults per provider when empty).",
                },
                "base_url": {
                    "type": "string",
                    "description": "Optional provider base URL override.",
                },
                "api_key": {
                    "type": "string",
                    "description": "Optional inline API key (prefer api_key_env; pass '***' or omit to keep existing key).",
                },
                "api_key_env": {
                    "type": "string",
                    "description": "Preferred environment variable name holding the reviewer API key.",
                },
                "auto_apply": {
                    "type": "boolean",
                    "description": "If true, write extracted memories directly (overflowing to Vault if full); if false, queue into review_candidates.",
                },
                "min_new_turns": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Minimum newly indexed turns before Stop hook spawns background review.",
                },
                "cooldown_sec": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 86400,
                    "description": "Minimum seconds between background runs for the same conversation.",
                },
                "timeout_sec": {
                    "type": "number",
                    "minimum": 1.0,
                    "maximum": 180.0,
                    "description": "HTTP / CLI timeout in seconds for reviewer calls.",
                },
                "max_messages": {
                    "type": "integer",
                    "minimum": 2,
                    "maximum": 100,
                    "description": "Maximum recent turns sent to the reviewer.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "auto_review_run",
        "description": (
            "Trigger immediate automatic memory recognition & summarization for a specific "
            "`conversation_id` or pending conversations in `review_queue`. Supports `dry_run=true` "
            "for zero-write preview."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "description": "Optional conversation ID to review (defaults to up to 3 pending sessions).",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace path override for project memory routing.",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, return extracted items without modifying files or DB.",
                },
                "force": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true (default for explicit MCP calls), bypass cooldown and disabled flags.",
                },
            },
            "additionalProperties": False,
        },
    },
]

RESOURCES_LIST: list[dict[str, Any]] = [
    {
        "uri": "memory://user",
        "name": "User Profile Memory",
        "description": "Curated user profile and durable preferences (USER.md).",
        "mimeType": "text/markdown",
    },
    {
        "uri": "memory://global",
        "name": "Global Memory",
        "description": "Curated cross-project durable knowledge (MEMORY.md).",
        "mimeType": "text/markdown",
    },
    {
        "uri": "memory://status",
        "name": "Hagemi Memory Status",
        "description": "Live Markdown dashboard with fill bars, vault/session counts, auto-review status, skill audit, and review queue.",
        "mimeType": "text/markdown",
    },
]


def _log_err(msg: str) -> None:
    try:
        sys.stderr.write(f"[hagemi-memory mcp] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _json_response(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _json_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _tool_json_result(payload: Any, is_error: bool | None = None) -> dict[str, Any]:
    if is_error is None and isinstance(payload, dict) and "ok" in payload:
        is_error = not bool(payload["ok"])
    return _tool_text_result(
        json.dumps(payload, ensure_ascii=False, indent=2),
        is_error=bool(is_error),
    )


class HagemiMCPServer:
    """Stateless-friendly JSON-RPC 2.0 MCP server backed by MemoryStore & MemoryDB."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else Path(cfg_mod.get_data_dir())
        self.db = MemoryDB(data_dir=self.data_dir)
        self.store = MemoryStore(data_dir=self.data_dir, db=self.db)
        try:
            self.store.ensure_default_seed()
        except Exception as exc:
            _log_err(f"Default seed check failed (non-fatal): {exc}")

    def close(self) -> None:
        if hasattr(self.db, "close"):
            try:
                self.db.close()
            except Exception:
                pass

    def _handle_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "memory_read":
            target = str(args.get("target") or "all")
            ws = args.get("workspace_path") or None
            if target not in ("user", "memory", "project", "all"):
                return _tool_json_result({"ok": False, "error": f"Invalid target: {target}"}, is_error=True)
            res = self.store.read(target, workspace_path=ws)
            return _tool_json_result(res)

        if name == "memory_add":
            target = str(args.get("target") or "")
            content = str(args.get("content") or "")
            if target not in ("user", "memory", "project") or not content.strip():
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "target (user|memory|project) and non-empty content are required."},
                    is_error=True,
                )
            res = self.store.add(
                target=target,
                content=content,
                workspace_path=args.get("workspace_path") or None,
                conversation_id=str(args.get("conversation_id") or ""),
                reason=str(args.get("reason") or ""),
            )
            return _tool_json_result(res)

        if name == "memory_replace":
            target = str(args.get("target") or "")
            old_text = str(args.get("old_text") or "")
            new_text = str(args.get("new_text") or "")
            if target not in ("user", "memory", "project") or not old_text or not new_text:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "target, old_text, and new_text are required."},
                    is_error=True,
                )
            res = self.store.replace(
                target=target,
                old_text=old_text,
                new_text=new_text,
                workspace_path=args.get("workspace_path") or None,
                conversation_id=str(args.get("conversation_id") or ""),
                reason=str(args.get("reason") or ""),
            )
            return _tool_json_result(res)

        if name == "memory_remove":
            target = str(args.get("target") or "")
            old_text = str(args.get("old_text") or "")
            if target not in ("user", "memory", "project") or not old_text:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "target and old_text are required."},
                    is_error=True,
                )
            res = self.store.remove(
                target=target,
                old_text=old_text,
                workspace_path=args.get("workspace_path") or None,
                conversation_id=str(args.get("conversation_id") or ""),
                reason=str(args.get("reason") or ""),
            )
            return _tool_json_result(res)

        if name == "memory_history":
            target = args.get("target") or None
            ws = str(args.get("workspace_path") or "").strip()
            ws_id = cfg_mod.workspace_id(ws) if ws else ""
            clamped_limit = max(1, min(int(args.get("limit", 20)), 100))
            if target in ("user", "memory"):
                revs = self.db.list_revisions(target=target, workspace_id="", limit=clamped_limit)
            elif target == "project":
                revs = self.db.list_revisions(target="project", workspace_id=ws_id, limit=clamped_limit)
            elif ws_id:
                combined = (
                    self.db.list_revisions(target="user", workspace_id="", limit=clamped_limit)
                    + self.db.list_revisions(target="memory", workspace_id="", limit=clamped_limit)
                    + self.db.list_revisions(target="project", workspace_id=ws_id, limit=clamped_limit)
                )
                combined.sort(key=lambda r: int(r.get("id", 0)), reverse=True)
                revs = combined[:clamped_limit]
            else:
                revs = self.db.list_revisions(target=None, workspace_id="", limit=clamped_limit)
            return _tool_json_result({"ok": True, "count": len(revs), "revisions": revs}, is_error=False)

        if name == "memory_rollback":
            rev_id = args.get("revision_id")
            if rev_id is None or isinstance(rev_id, bool):
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "revision_id integer is required."},
                    is_error=True,
                )
            res = self.store.rollback(
                revision_id=int(rev_id),
                conversation_id=str(args.get("conversation_id") or ""),
            )
            return _tool_json_result(res)

        if name == "vault_save":
            title = str(args.get("title") or "").strip()
            content = str(args.get("content") or "").strip()
            if not title or not content:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "title and content are required."},
                    is_error=True,
                )
            tags = args.get("tags")
            if tags is not None and not isinstance(tags, list):
                tags = [str(tags)]
            res = self.db.vault_save(
                title=title,
                content=content,
                tags=[str(t) for t in tags] if tags else None,
                workspace_path=str(args.get("workspace_path") or ""),
                source_conversation_id=str(args.get("source_conversation_id") or ""),
                confidence=float(args.get("confidence", 1.0)),
            )
            return _tool_json_result(res)

        if name == "vault_search":
            query = str(args.get("query") or "").strip()
            if not query:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "query is required."},
                    is_error=True,
                )
            tags = args.get("tags")
            if tags is not None and not isinstance(tags, list):
                tags = [str(tags)]
            search_mode = str(args.get("search_mode") or "hybrid").strip().lower()
            if search_mode not in ("hybrid", "fts", "semantic"):
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": f"Invalid search_mode: {search_mode!r}."},
                    is_error=True,
                )
            results = self.db.vault_search(
                query=query,
                tags=[str(t) for t in tags] if tags else None,
                workspace_path=args.get("workspace_path") or None,
                limit=max(1, min(int(args.get("limit", 10)), 50)),
                search_mode=search_mode,
            )
            mode_used = self._resolve_mode_used(results, search_mode)
            return _tool_json_result(
                {
                    "ok": True,
                    "query": query,
                    "search_mode_used": mode_used,
                    "count": len(results),
                    "results": results,
                },
                is_error=False,
            )

        if name == "vault_delete":
            note_id = args.get("note_id")
            if note_id is None or isinstance(note_id, bool):
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "note_id integer is required."},
                    is_error=True,
                )
            res = self.db.vault_delete(int(note_id))
            return _tool_json_result(res)

        if name == "session_search":
            query = str(args.get("query") or "").strip()
            if not query:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "query is required."},
                    is_error=True,
                )
            days_raw = args.get("days")
            days = int(days_raw) if days_raw is not None and not isinstance(days_raw, bool) else None
            search_mode = str(args.get("search_mode") or "hybrid").strip().lower()
            if search_mode not in ("hybrid", "fts", "semantic"):
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": f"Invalid search_mode: {search_mode!r}."},
                    is_error=True,
                )
            results = self.db.session_search(
                query=query,
                workspace_path=args.get("workspace_path") or None,
                limit=max(1, min(int(args.get("limit", 8)), 50)),
                days=days,
                search_mode=search_mode,
            )
            mode_used = self._resolve_mode_used(results, search_mode)
            return _tool_json_result(
                {
                    "ok": True,
                    "query": query,
                    "search_mode_used": mode_used,
                    "count": len(results),
                    "results": results,
                },
                is_error=False,
            )

        if name == "session_get":
            conv_id = str(args.get("conversation_id") or "").strip()
            if not conv_id:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "conversation_id is required."},
                    is_error=True,
                )
            res = self.db.session_get(
                conversation_id=conv_id,
                max_turns=max(1, min(int(args.get("max_turns", 30)), 200)),
            )
            return _tool_json_result(res)

        if name == "skill_audit":
            cfg = cfg_mod.load_config(self.data_dir)
            ws = args.get("workspace_path") or None
            roots = discover_skill_roots(ws)
            stale_days = int(args.get("stale_days", cfg.skill_stale_days))
            archive_days = int(args.get("archive_days", cfg.skill_archive_days))
            res = self.db.skill_audit(
                skill_roots=roots or None,
                stale_days=stale_days,
                archive_days=archive_days,
            )
            return _tool_json_result(res)

        if name == "skill_record_use":
            skill_name = str(args.get("skill_name") or "").strip()
            if not skill_name:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "skill_name is required."},
                    is_error=True,
                )
            res = self.db.skill_record_use(
                skill_name=skill_name,
                skill_path=str(args.get("skill_path") or ""),
                source="tool",
            )
            return _tool_json_result(res)

        if name == "memory_import":
            res = self.store.import_hermes(
                source_dir=args.get("source_dir") or None,
                workspace_path=args.get("workspace_path") or None,
            )
            return _tool_json_result(res)

        if name == "memory_export":
            dest_dir = str(args.get("dest_dir") or "").strip()
            if not dest_dir:
                return _tool_json_result(
                    {"ok": False, "error": "INVALID_PARAMS", "message": "dest_dir is required."},
                    is_error=True,
                )
            res = self.store.export_hermes(
                dest_dir=dest_dir,
                workspace_path=args.get("workspace_path") or None,
            )
            return _tool_json_result(res)

        if name == "memory_status":
            ws = args.get("workspace_path") or None
            md = render_status_markdown(self.store, self.db, workspace_path=ws)
            return _tool_text_result(md, is_error=False)

        if name == "review_queue":
            action = str(args.get("action") or "").strip().lower()
            if action == "list":
                status = str(args.get("status") or "pending")
                limit = max(1, min(int(args.get("limit", 20)), 100))
                items = self.db.review_queue_list(status=status, limit=limit)
                return _tool_json_result(
                    {"ok": True, "action": "list", "status": status, "count": len(items), "items": items},
                    is_error=False,
                )
            if action == "mark":
                conv_id = str(args.get("conversation_id") or "").strip()
                if not conv_id:
                    return _tool_json_result(
                        {"ok": False, "error": "INVALID_PARAMS", "message": "conversation_id is required for action='mark'."},
                        is_error=True,
                    )
                status = str(args.get("status") or "reviewed")
                summary = str(args.get("summary") or "")
                res = self.db.review_queue_mark(conversation_id=conv_id, status=status, summary=summary)
                return _tool_json_result(res)
            if action == "candidates":
                status = str(args.get("status") or "pending")
                limit = max(1, min(int(args.get("limit", 30)), 100))
                items = self.db.candidate_list(status=status, limit=limit)
                return _tool_json_result(
                    {
                        "ok": True,
                        "action": "candidates",
                        "status": status,
                        "count": len(items),
                        "candidates": items,
                        "items": items,
                    },
                    is_error=False,
                )
            if action in ("accept", "dismiss"):
                cand_id = args.get("candidate_id")
                if cand_id is None or isinstance(cand_id, bool):
                    return _tool_json_result(
                        {
                            "ok": False,
                            "error": "INVALID_PARAMS",
                            "message": f"candidate_id integer is required for action={action!r}.",
                        },
                        is_error=True,
                    )
                res = self.db.candidate_resolve(int(cand_id), action=action, store=self.store)
                return _tool_json_result(res)
            return _tool_json_result(
                {
                    "ok": False,
                    "error": "INVALID_PARAMS",
                    "message": f"Invalid action: {action!r}. Expected 'list', 'mark', 'candidates', 'accept', or 'dismiss'.",
                },
                is_error=True,
            )

        if name == "memory_config":
            action = str(args.get("action") or "get").strip().lower()
            if action == "get":
                cfg = cfg_mod.load_config(self.data_dir)
                return _tool_json_result(
                    {
                        "ok": True,
                        "action": "get",
                        "limits": self._limits_dict(cfg),
                        "user_rule": self.store.user_rule_status(),
                    },
                    is_error=False,
                )
            if action == "set":
                bounds: dict[str, tuple[int, int]] = {
                    "user_char_limit": (200, 50000),
                    "memory_char_limit": (200, 50000),
                    "project_char_limit": (200, 50000),
                    "nudge_interval_turns": (1, 100),
                    "skill_stale_days": (1, 365),
                    "skill_archive_days": (1, 730),
                }
                updates: dict[str, Any] = {}
                for field, (lo, hi) in bounds.items():
                    if field in args and args[field] is not None:
                        val = args[field]
                        if isinstance(val, bool) or not isinstance(val, int):
                            return _tool_json_result(
                                {
                                    "ok": False,
                                    "error": "INVALID_PARAMS",
                                    "message": f"{field} must be an integer between {lo} and {hi}.",
                                },
                                is_error=True,
                            )
                        if val < lo or val > hi:
                            return _tool_json_result(
                                {
                                    "ok": False,
                                    "error": "INVALID_PARAMS",
                                    "message": f"{field} must be between {lo} and {hi} (got {val}).",
                                },
                                is_error=True,
                            )
                        updates[field] = val
                if "pin_user_to_rules" in args and args["pin_user_to_rules"] is not None:
                    pin_val = args["pin_user_to_rules"]
                    if not isinstance(pin_val, bool):
                        return _tool_json_result(
                            {
                                "ok": False,
                                "error": "INVALID_PARAMS",
                                "message": "pin_user_to_rules must be a boolean.",
                            },
                            is_error=True,
                        )
                    updates["pin_user_to_rules"] = pin_val
                try:
                    cfg = cfg_mod.save_config(updates, data_dir=self.data_dir)
                except ValueError as exc:
                    return _tool_json_result(
                        {"ok": False, "error": "INVALID_PARAMS", "message": str(exc)},
                        is_error=True,
                    )
                sync_res = self.store.sync_user_rule()
                return _tool_json_result(
                    {
                        "ok": True,
                        "action": "set",
                        "limits": self._limits_dict(cfg),
                        "user_rule": self.store.user_rule_status(),
                        "user_rule_sync": sync_res,
                    },
                    is_error=False,
                )
            return _tool_json_result(
                {
                    "ok": False,
                    "error": "INVALID_PARAMS",
                    "message": f"Invalid action: {action!r}. Expected 'get' or 'set'.",
                },
                is_error=True,
            )

        if name == "semantic_config":
            action = str(args.get("action") or "").strip().lower()
            if action == "get":
                cfg = cfg_mod.load_config(self.data_dir)
                return _tool_json_result(
                    {
                        "ok": True,
                        "action": "get",
                        "semantic": cfg_mod.public_semantic_dict(cfg),
                        "stats": self.db.get_vector_stats(cfg),
                    },
                    is_error=False,
                )
            if action == "set":
                sem_fields = (
                    "mode",
                    "model",
                    "base_url",
                    "api_key",
                    "api_key_env",
                    "dim",
                    "timeout_sec",
                    "rrf_k",
                    "fts_weight",
                    "semantic_weight",
                    "min_similarity",
                    "embed_on_save",
                )
                sem_updates = {k: args[k] for k in sem_fields if k in args}
                try:
                    cfg = cfg_mod.save_config({"semantic": sem_updates}, data_dir=self.data_dir)
                except ValueError as exc:
                    return _tool_json_result(
                        {"ok": False, "error": "INVALID_PARAMS", "message": str(exc)},
                        is_error=True,
                    )
                return _tool_json_result(
                    {
                        "ok": True,
                        "action": "set",
                        "semantic": cfg_mod.public_semantic_dict(cfg),
                        "stats": self.db.get_vector_stats(cfg),
                    },
                    is_error=False,
                )
            if action == "test":
                cfg = cfg_mod.load_config(self.data_dir)
                test_res = SemanticEngine(cfg).test_connection()
                return _tool_json_result(
                    {
                        "ok": bool(test_res.get("ok")),
                        "action": "test",
                        "mode": test_res.get("mode", ""),
                        "model": test_res.get("model", ""),
                        "dim": test_res.get("dim", 0),
                        "latency_ms": test_res.get("latency_ms", 0.0),
                        "error": test_res.get("error", ""),
                        "semantic": cfg_mod.public_semantic_dict(cfg),
                    },
                    is_error=not bool(test_res.get("ok")),
                )
            return _tool_json_result(
                {"ok": False, "error": "INVALID_PARAMS", "message": f"Invalid action: {action!r}. Expected 'get', 'set', or 'test'."},
                is_error=True,
            )

        if name == "semantic_reindex":
            scope = str(args.get("scope") or "all").strip().lower()
            limit = max(1, min(int(args.get("limit", 200)), 5000))
            force = bool(args.get("force", False))
            res = self.db.semantic_reindex(scope=scope, limit=limit, force=force)
            return _tool_json_result(res)

        if name == "auto_review_config":
            action = str(args.get("action") or "get").strip().lower()
            if action == "get":
                cfg = cfg_mod.load_config(self.data_dir)
                return _tool_json_result(
                    {
                        "ok": True,
                        "action": "get",
                        "auto_review": cfg_mod.public_auto_review_dict(cfg),
                        "recent_runs": self.db.list_auto_review_runs(limit=10),
                    },
                    is_error=False,
                )
            if action == "set":
                ar_fields = (
                    "enabled",
                    "mode",
                    "provider",
                    "model",
                    "base_url",
                    "api_key",
                    "api_key_env",
                    "auto_apply",
                    "min_new_turns",
                    "cooldown_sec",
                    "timeout_sec",
                    "max_messages",
                )
                ar_updates = {k: args[k] for k in ar_fields if k in args}
                try:
                    cfg = cfg_mod.save_config({"auto_review": ar_updates}, data_dir=self.data_dir)
                except ValueError as exc:
                    return _tool_json_result(
                        {"ok": False, "error": "INVALID_PARAMS", "message": str(exc)},
                        is_error=True,
                    )
                return _tool_json_result(
                    {
                        "ok": True,
                        "action": "set",
                        "auto_review": cfg_mod.public_auto_review_dict(cfg),
                        "recent_runs": self.db.list_auto_review_runs(limit=10),
                    },
                    is_error=False,
                )
            return _tool_json_result(
                {
                    "ok": False,
                    "error": "INVALID_PARAMS",
                    "message": f"Invalid action: {action!r}. Expected 'get' or 'set'.",
                },
                is_error=True,
            )

        if name == "auto_review_run":
            conv_id = str(args.get("conversation_id") or "").strip() or None
            ws = str(args.get("workspace_path") or "").strip()
            dry_run = bool(args.get("dry_run", False))
            force = bool(args.get("force", True))
            res = run_auto_review(
                conversation_id=conv_id,
                workspace_path=ws,
                data_dir=self.data_dir,
                dry_run=dry_run,
                force=force,
            )
            return _tool_json_result(res)

        raise KeyError(name)

    @staticmethod
    def _limits_dict(cfg: cfg_mod.MemoryConfig) -> dict[str, Any]:
        return {
            "user_char_limit": cfg.user_char_limit,
            "memory_char_limit": cfg.memory_char_limit,
            "project_char_limit": cfg.project_char_limit,
            "nudge_interval_turns": cfg.nudge_interval_turns,
            "skill_stale_days": cfg.skill_stale_days,
            "skill_archive_days": cfg.skill_archive_days,
            "pin_user_to_rules": bool(getattr(cfg, "pin_user_to_rules", True)),
        }

    def _resolve_mode_used(self, results: list[dict[str, Any]], requested_mode: str) -> str:
        if results and isinstance(results[0], dict) and results[0].get("search_mode_used"):
            return str(results[0]["search_mode_used"])
        if requested_mode == "fts":
            return "fts"
        cfg = cfg_mod.load_config(self.data_dir)
        if not cfg.semantic.is_enabled():
            return "fts"
        return requested_mode

    def _handle_resource_read(self, uri: str) -> dict[str, Any]:
        if uri == "memory://user":
            data = self.store.read("user")
            content = str(data.get("content") or "")
            text = f"# User Profile Memory\n\n{content}\n" if content.strip() else "# User Profile Memory\n\n_(empty)_\n"
            return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}

        if uri == "memory://global":
            data = self.store.read("memory")
            content = str(data.get("content") or "")
            text = f"# Global Memory\n\n{content}\n" if content.strip() else "# Global Memory\n\n_(empty)_\n"
            return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}

        if uri == "memory://status":
            md = render_status_markdown(self.store, self.db, workspace_path=None)
            return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": md}]}

        raise KeyError(uri)

    def handle_request(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _json_error(msg.get("id") if isinstance(msg, dict) else None, ERR_INVALID_REQUEST, "Invalid JSON-RPC 2.0 request")

        method = msg.get("method")
        has_id = "id" in msg
        req_id = msg.get("id")
        params = msg.get("params")
        if params is None:
            params = {}

        if not isinstance(method, str) or not method:
            if not has_id:
                return None
            return _json_error(req_id, ERR_INVALID_REQUEST, "Missing method")

        if method in ("notifications/initialized", "initialized", "notifications/cancelled", "notifications/roots/list_changed"):
            return _json_response(req_id, {}) if has_id else None

        if not has_id and method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                proto = params.get("protocolVersion") if isinstance(params, dict) else None
                version = str(proto) if isinstance(proto, str) and proto.strip() else DEFAULT_PROTOCOL_VERSION
                return _json_response(
                    req_id,
                    {
                        "protocolVersion": version,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                        "serverInfo": {
                            "name": SERVER_NAME,
                            "version": SERVER_VERSION,
                        },
                        "instructions": (
                            "Hagemi Memory manages curated frozen memory (user/memory/project), "
                            "an FTS5 + optional semantic vector (Hybrid RRF) overflow vault and session search, "
                            "automatic background memory recognition & summarization (heuristic/llm_api/agy_cli), "
                            "skill usage auditing across global and plugin skills, revision rollback, "
                            "Hermes import/export, and a background review queue."
                        ),
                    },
                )

            if method == "ping":
                return _json_response(req_id, {})

            if method == "tools/list":
                return _json_response(req_id, {"tools": TOOL_DEFINITIONS})

            if method == "tools/call":
                if not isinstance(params, dict):
                    return _json_error(req_id, ERR_INVALID_PARAMS, "tools/call params must be an object")
                tool_name = params.get("name")
                tool_args = params.get("arguments") or {}
                if not isinstance(tool_name, str) or not tool_name:
                    return _json_error(req_id, ERR_INVALID_PARAMS, "Missing tool name")
                if not isinstance(tool_args, dict):
                    return _json_error(req_id, ERR_INVALID_PARAMS, "Tool arguments must be an object")
                try:
                    result = self._handle_tool_call(tool_name, tool_args)
                except KeyError:
                    return _json_error(req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name}")
                return _json_response(req_id, result)

            if method == "resources/list":
                return _json_response(req_id, {"resources": RESOURCES_LIST})

            if method == "resources/read":
                if not isinstance(params, dict) or not isinstance(params.get("uri"), str):
                    return _json_error(req_id, ERR_INVALID_PARAMS, "resources/read requires a string 'uri'")
                uri = params["uri"]
                try:
                    result = self._handle_resource_read(uri)
                except KeyError:
                    return _json_error(req_id, ERR_INVALID_PARAMS, f"Resource not found: {uri}")
                return _json_response(req_id, result)

            if not has_id:
                return None
            return _json_error(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

        except Exception as exc:
            _log_err(f"Error handling {method}: {exc}\n{traceback.format_exc()}")
            if not has_id:
                return None
            return _json_error(req_id, ERR_INTERNAL, f"Internal server error: {exc}")


# Backwards-compatible alias
HermesMCPServer = HagemiMCPServer


def _read_exact(stream: Any, n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_frame(stdin_buf: Any) -> tuple[bytes | None, str]:
    """Read one JSON-RPC message in either NDJSON or Content-Length framing."""
    while True:
        line = stdin_buf.readline()
        if not line:
            return None, "eof"
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.startswith((b"{", b"[")):
            return stripped, "ndjson"

        headers: dict[str, str] = {}
        first = stripped.decode("ascii", errors="replace")
        if ":" in first:
            k, v = first.split(":", 1)
            headers[k.strip().lower()] = v.strip()

        while True:
            hline = stdin_buf.readline()
            if not hline:
                return None, "eof"
            if hline in (b"\r\n", b"\n"):
                break
            hstr = hline.decode("ascii", errors="replace").strip()
            if ":" in hstr:
                k, v = hstr.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        cl_raw = headers.get("content-length")
        if cl_raw is None:
            _log_err(f"Ignoring framed message without Content-Length header: {headers}")
            continue
        try:
            length = int(cl_raw)
        except ValueError:
            _log_err(f"Invalid Content-Length value: {cl_raw!r}")
            continue
        if length < 0:
            continue
        body = _read_exact(stdin_buf, length)
        if len(body) < length:
            return None, "eof"
        return body, "content-length"


def _write_frame(stdout_buf: Any, payload: dict[str, Any], mode: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if mode == "content-length":
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stdout_buf.write(header + raw)
    else:
        stdout_buf.write(raw + b"\n")
    stdout_buf.flush()


def serve_stdio(
    stdin_buf: Any | None = None,
    stdout_buf: Any | None = None,
    data_dir: Path | None = None,
) -> int:
    in_stream = stdin_buf if stdin_buf is not None else sys.stdin.buffer
    out_stream = stdout_buf if stdout_buf is not None else sys.stdout.buffer

    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    server = HagemiMCPServer(data_dir=data_dir)
    try:
        while True:
            raw_bytes, mode = _read_frame(in_stream)
            if raw_bytes is None:
                break
            try:
                msg = json.loads(raw_bytes.decode("utf-8"))
            except Exception as exc:
                _log_err(f"JSON parse error: {exc}")
                _write_frame(out_stream, _json_error(None, ERR_PARSE, f"Parse error: {exc}"), mode)
                continue

            if isinstance(msg, list):
                responses = []
                for item in msg:
                    resp = server.handle_request(item)
                    if resp is not None:
                        responses.append(resp)
                if responses:
                    raw = json.dumps(responses, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    if mode == "content-length":
                        out_stream.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
                    else:
                        out_stream.write(raw + b"\n")
                    out_stream.flush()
                continue

            resp = server.handle_request(msg)
            if resp is not None:
                _write_frame(out_stream, resp, mode)
    finally:
        server.close()
    return 0


def main() -> int:
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
