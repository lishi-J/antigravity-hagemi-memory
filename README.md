<div align="center">

<img src="assets/logo.png" width="96" height="96" alt="Hagemi Memory Logo" />

# Hagemi Memory

**5-layer persistent memory, automatic background review & summarization, CJK + English Hybrid RRF semantic recall, skill curation, and a lightweight bilingual Aux Pane UI for Google Antigravity.**

[![Google Antigravity Plugin](https://img.shields.io/badge/Google%20Antigravity-Plugin-4285F4?style=flat-square&logo=google&logoColor=white)](https://antigravity.google/)
![AGY Hooks + MCP + Sidecar UI](https://img.shields.io/badge/AGY-Hooks%20%2B%20MCP%20%2B%20Sidecar%20UI-8B5CF6?style=flat-square)
![Python 3 Zero Dependencies](https://img.shields.io/badge/Python%203-Zero%20Dependencies-0EA5E9?style=flat-square&logo=python&logoColor=white)
![Version 1.0.0](https://img.shields.io/badge/Version-1.0.0-6366F1?style=flat-square)
[![License: MIT](https://img.shields.io/badge/License-MIT-34d399?style=flat-square)](LICENSE)

**English** · [简体中文](README.zh-CN.md)

</div>

## Overview

**Hagemi Memory (哈基米记忆)** is a native, zero-dependency global plugin for **Google Antigravity** combining **Lifecycle Hooks**, a **22-tool MCP Server**, **Automatic Background Memory Recognition & Summarization**, **Optional 5-Provider Semantic Vector + Hybrid RRF Recall**, a **Bilingual CN/EN Aux Pane Sidebar UI**, **Agent Rules**, and **Bundled Skills**.

Instead of bloating every prompt with unbounded Markdown or losing hard-won context across conversations, Hagemi Memory organizes durable knowledge into **5 purposeful layers**:

1. **Layer 1 — Curated Frozen Memory (`user`, `memory`, `project`)**: Compact, strictly bounded entries (default `1,375 / 2,200 / 2,200` chars, live-adjustable via the sidebar UI or `memory_config`) injected once at `SessionStart` for prompt-cache stability.
2. **Layer 2 — Long-Term Overflow Vault**: Tagged, full-text & hybrid-searchable technical notes in SQLite so curated memory never bloats.
3. **Layer 3 — Episodic Session History (CJK + English FTS5 & Optional Hybrid RRF)**: Automatic incremental transcript indexing at `Stop` with BM25 ranking, optional cosine-similarity Weighted RRF fusion, recency decay, workspace boost, and native CJK bigram + English tokenization.
4. **Layer 4 — Procedural Memory & Skill Evolution**: Automatic `PostToolUse` tracking whenever a skill is read, plus unified auditing across both user skills (`~/.gemini/config/skills/`) and installed plugin skills (`~/.gemini/config/plugins/*/skills/`).
5. **Layer 5 — Safety, Versioning & Automatic Background Review**: Secret/prompt-injection/invisible-Unicode defense, SQLite revision history with one-click rollback, non-blocking background memory extraction (`heuristic`, `llm_api`, `agy_cli`), and 1-click candidate triage.

> **Inspiration & Hermes Agent Compatibility**: Hagemi Memory is thoughtfully inspired by [Nous Research's Hermes Agent](https://github.com/NousResearch/hermes-agent) persistent memory architecture and preserves **100% migration compatibility** with `$HERMES_HOME/memories`, `~/.hermes/memories`, Windows `%LOCALAPPDATA%/hermes/memories`, and workspace `.hermes.md` files via `memory_import` / `memory_export`. Building on that foundation, Hagemi Memory expands the system natively for Google Antigravity with strict per-workspace `PROJECT.md` isolation, native CJK + English Hybrid RRF semantic recall, non-blocking background recognition & summarization, live-adjustable capacity limits, plugin-aware skill curation, and a zero-bloat bilingual Aux Pane UI.

## Features

- **5-Layer Persistent Architecture**: Cleanly separates personal preferences (`USER.md`), cross-project engineering facts (`MEMORY.md`), per-repo conventions (`PROJECT.md`), detailed runbooks (Overflow Vault), and indexed past transcripts (SQLite FTS5 + vectors).
- **Compaction-Proof `<user_rules>` Pinning (`pin_user_to_rules`)**: Automatically mirrors `USER.md` into a local, auto-gitignored `always_on` rule file (`rules/USER_PROFILE.local.md`, ignored via `rules/*.local.md`) so your persona and preferences stay at top system priority across long conversations without compaction drift—while remaining live-editable via MCP or the sidebar and automatically deduplicated from the `SessionStart` snapshot to prevent duplicate token waste (toggleable anytime via `pin_user_to_rules`).
- **Automatic Background Review & Summarization**: Detached `Stop`-hook worker (non-blocking `<15ms` return, guarded by cooldown & lockfile) extracts durable preferences and project facts automatically via zero-key bilingual `heuristic` rules, `llm_api` (`gemini` / `openai` / `ollama`), or `agy_cli`—either queuing safe 1-click candidates or writing silently when `auto_apply` is enabled.
- **Lightweight Bilingual Aux Pane UI**: Native Antigravity sidecar (`sidecars/panel/`, zero `node_modules`, zero CDN assets) defaulting to Simplified Chinese with instant `中 / EN` toggle, `A-` / `A+` font-size scaling (`13px`–`17px`), live capacity-limit presets, inline `§`-entry editing, Auto-Review controls & 1-click candidate Accept/Dismiss, Hybrid search, skill health, and one-click revision rollback.
- **Live-Adjustable Capacity Limits**: Update `user_char_limit`, `memory_char_limit`, `project_char_limit`, and `nudge_interval_turns` anytime via the sidebar UI or `memory_config`—running MCP servers and hooks dynamically reload `config.json` without restarting Antigravity.
- **Optional 5-Provider Semantic Vector + Hybrid RRF**: Compact IEEE-754 `float32` BLOBs inside `state.db` blending CJK + English FTS5 and Cosine Similarity across `off`, `ollama`, `gemini`, `openai`, and `local_hash`, with seamless offline fallback to FTS5.
- **Plugin-Aware Skill Curator**: Tracks `SKILL.md` reads automatically via `PostToolUse` and audits both `~/.gemini/config/skills/` and `~/.gemini/config/plugins/*/skills/` (`active`, `stale >14d`, `archive_candidate >30d`, `never_used`).
- **Zero External Dependencies**: 100% Python 3 standard library (`sqlite3` WAL + FTS5, `urllib.request`, `http.server`, `array`, `struct`) + vanilla HTML/CSS/ES6. No `pip install`, no `node_modules`, no build step.
- **Defense-in-Depth & Fail-Open Reliability**: Blocks API keys (`sk-...`, `ghp_...`, `AIza...`, `AKIA...`, private keys, Slack tokens), prompt injection, and hidden zero-width/bidi Unicode on every write; masks all provider secrets; forces UTF-8 across Windows/macOS/Linux; `Stop` always returns `{"decision": "allow"}`.

## Architecture & Comparison (Hagemi Memory vs Hermes Agent)

| Capability | Hermes Agent | Hagemi Memory v1.0 (Antigravity Plugin) |
| :--- | :--- | :--- |
| **Curated Memory Stores** | `USER.md` (1,375) + `MEMORY.md` (2,200) | `USER.md` + `MEMORY.md` **+ workspace-isolated `PROJECT.md` with live-adjustable limits (`memory_config` & UI presets)** |
| **Prompt-Cache Stability** | Frozen snapshot at session start | Frozen snapshot injected once via `SessionStart` hook (`injectSteps`) |
| **Entry Discipline** | `§` delimiter, unique substring replace/remove, hard char cap | `§` delimiter, atomic writes, `CAPACITY_EXCEEDED` / `AMBIGUOUS_MATCH` / `NOT_FOUND` guards |
| **Long-Term Overflow** | Manual trimming | **Dedicated SQLite FTS5 + Hybrid Vector Vault (`vault_save` / `vault_search` / `vault_delete`) with auto-overflow** |
| **Session & Semantic Recall** | SQLite FTS5 session search | **O(delta) `Stop`-hook indexing + native CJK bigram/EN FTS5 + Optional 5-Provider Weighted RRF** |
| **Background Review** | Background review loop | **Non-blocking detached `Stop` worker (`heuristic` / `llm_api` / `agy_cli`) + safe `review_candidates` queue & `auto_apply` + `/automation` skill** |
| **Visual Sidebar Inspector** | CLI / flat files | **Zero-bloat bilingual CN/EN Aux Pane UI (`sidecars/panel/`, `A-`/`A+`, live limits, 1-click candidate triage & rollback)** |
| **Periodic Memory Nudges** | Turn-interval reflection prompts | Debounced `PreInvocation` nudge strictly gated on `invocationNum == 0` |
| **Procedural Skills** | Skill creation & refinement | **Auto `PostToolUse` tracking + `skill_audit` across both global & plugin skill directories (14d stale / 30d archive)** |
| **Safety & Audit Recovery** | Injection checks / flat files | **Secret/injection/bidi-Unicode scanner + full SQLite `memory_revisions` + one-click `memory_rollback`** |
| **Cross-Tool Portability** | Native `~/.hermes/memories/` | **100% bi-directional `memory_import` (`$HERMES_HOME`, `~/.hermes`, `%LOCALAPPDATA%`, `.hermes.md` + Vault overflow) & `memory_export`** |

## Automatic Background Review & Summarization

Hagemi Memory brings zero-friction, background memory recognition to Antigravity without ever slowing down your conversation:

1. **Detached `Stop`-Hook Trigger**: When `Stop` finishes incremental transcript indexing and newly indexed turns reach `min_new_turns` (default `2`), it checks `cooldown_sec` (default `120s`) and a non-blocking lockfile (`.auto_review.lock`), then spawns `scripts/auto_review.py` fully detached—returning `{"decision": "allow"}` in milliseconds.
2. **Four Extraction Modes**:
   - `heuristic` *(default, zero API keys)*: Bilingual Chinese + English signal extractor recognizing explicit durable directives, preferences, and environment/project facts (e.g. `记住`, `以后都`, `不要用`, `禁止`, `偏好`, `端口`, `remember that`, `always use`, `never use`, `prefer`), routing cleanly to `user` / `memory` / `project`.
   - `llm_api`: Structured side-model extraction via **Gemini** (`gemini-2.5-flash`), **OpenAI-compatible** (`gpt-4o-mini`), or local **Ollama** (`qwen2.5:7b`) using current memory snapshots and strict routing/no-secrets rules.
   - `agy_cli`: Headless `agy -p` extraction fallback when the Antigravity CLI is available on `PATH`.
   - `off`: Disables automatic background spawning while keeping manual `memory-review` and `/automation` available.
3. **Candidate Queue vs. Silent Auto-Apply**:
   - By default (`auto_apply: false`), extracted takeaways enter SQLite `review_candidates` for **1-click Accept / Dismiss** in the sidebar **Review** tab or via `review_queue(action="candidates"|"accept"|"dismiss")`.
   - Enable `auto_apply: true` (ideal with `llm_api`) to write validated items directly into `USER.md` / `MEMORY.md` / `PROJECT.md` (with automatic Vault overflow and full revision rollback!).

## Lightweight Bilingual Aux Pane Sidebar UI

Open [Hagemi Memory](sidecar://hagemi-memory/panel/) directly in Antigravity chat or from the Aux Pane sidebar. Built with vanilla HTML/CSS/ES6 (**zero `node_modules`**, **zero external CDN assets**), strictly bound to `127.0.0.1` with `ANTIGRAVITY_SIDECAR_UI_TOKEN` authentication, and synced live with Antigravity `theme-change` and `workspace-change` events.

| Tab | Capabilities |
| :--- | :--- |
| **Memory (`核心记忆`)** | `USER` / `MEMORY` / `PROJECT` capacity bars, collapsible **Capacity Limits** presets (`1375/2200/2200`, `2200/4500/6500`, `4000/8000/12000`) & live custom inputs, inline `§`-entry CRUD with security checks, plus collapsible **Revisions** drawer with **one-click rollback**. |
| **Recall (`历史检索`)** | Unified Vault & Session search with `Hybrid` / `FTS5` / `Semantic` mode pills, full conversation turn inspector, Vault note deletion, and quick **+ Save Vault Note** composer. |
| **Review (`复盘技能`)** | Compact **Auto-Review & Summarization** control card (status pill, collapsible mode/provider/`auto_apply` settings, **Run Now** button), **Smart Candidates** list with 1-click **Accept / Dismiss**, pending `review_queue` inspector, and **Skill Health Audit** (`Active`, `Stale >14d`, `Archive >30d`, `Never Used`). |
| **Vector (`语义向量`)** | Provider selector (`off` / `ollama` / `gemini` / `openai` / `local_hash`), contextual endpoint/model/`api_key_env` fields, Hybrid FTS/Semantic weight slider, **Test Connection**, and **Reindex Vectors** with live Vault/Session coverage meters. |

Header toolbar includes **`中 / EN`** instant language switch (Simplified Chinese default) and **`A-` / `A+`** 4-step font scaling (`13px` / `14px` / `15.5px` / `17px`).

## Optional Semantic Vector & Hybrid RRF Search

Semantic search is **opt-in** (`mode: "off"` by default) so Hagemi Memory stays zero-overhead out of the box. Embeddings are packed as compact IEEE-754 `float32` BLOBs inside `state.db` (`embeddings` table, keyed by `(item_type, item_id, model_key)` with `content_hash` deduplication). `search_mode="hybrid"` fuses CJK + English FTS5 and Cosine Similarity via Weighted RRF (`rrf_k=60`, `min_similarity=0.18`) and **falls back cleanly to FTS5** whenever vectors are disabled or unreachable.

| Mode | Default Model | Default Endpoint / Key Env | Best For |
| :--- | :--- | :--- | :--- |
| `off` | — | — | Default; zero overhead, pure CJK + English FTS5 |
| `ollama` | `nomic-embed-text` | `http://127.0.0.1:11434` (`/api/embed` + `/api/embeddings` fallback) | Private local neural embeddings on your machine |
| `gemini` | `gemini-embedding-001` | `https://generativelanguage.googleapis.com/v1beta` · `GEMINI_API_KEY` | High-quality multilingual embeddings (`RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`) |
| `openai` | `text-embedding-3-small` | `https://api.openai.com/v1` · `OPENAI_API_KEY` | OpenAI or any OpenAI-compatible `/embeddings` endpoint |
| `local_hash` | `char-ngram-256` | Offline (`dim: 256`, `<1ms`) | Zero-setup air-gapped fuzzy CJK + English similarity & testing |

## MCP Tools (22 Tools) & Lifecycle Hooks Reference

### MCP Tools (`hagemi-memory` server — 22 tools)

| Layer | Tool | Key Parameters | Purpose |
| :--- | :--- | :--- | :--- |
| **1 · Curated** | `memory_read` | `target` (`user\|memory\|project\|all`), `workspace_path?` | Read live curated entries and capacity usage |
| **1 · Curated** | `memory_add` | `target`, `content`, `workspace_path?`, `reason?`, `conversation_id?` | Add a scanned entry with duplicate & cap checks |
| **1 · Curated** | `memory_replace` | `target`, `old_text`, `new_text`, `workspace_path?`, `reason?` | Replace a unique substring atomically |
| **1 · Curated** | `memory_remove` | `target`, `old_text`, `workspace_path?`, `reason?` | Remove a unique matching entry atomically |
| **1 · Config** | `memory_config` | `action?` (`get\|set`), `user_char_limit?`, `memory_char_limit?`, `project_char_limit?`, `nudge_interval_turns?`, `skill_stale_days?`, `skill_archive_days?`, `pin_user_to_rules?` | View or dynamically adjust capacity ceilings, thresholds & `<user_rules>` pinning (live reload, no restart) |
| **2 · Vault** | `vault_save` | `title`, `content`, `tags?`, `workspace_path?`, `confidence?` | Save detailed technical notes (with security scan & optional auto-embed) |
| **2 · Vault** | `vault_search` | `query`, `tags?`, `workspace_path?`, `limit?`, `search_mode?` (`hybrid\|fts\|semantic`) | CJK + English FTS5 / Hybrid RRF / Semantic search across Vault notes |
| **2 · Vault** | `vault_delete` | `note_id` | Delete an obsolete Vault note and its embeddings by ID |
| **3 · Sessions** | `session_search` | `query`, `workspace_path?`, `limit?`, `days?`, `search_mode?` (`hybrid\|fts\|semantic`) | Search past transcripts (FTS5 / Hybrid RRF + recency + workspace boost) |
| **3 · Sessions** | `session_get` | `conversation_id`, `max_turns?` | Retrieve structured turns from a past conversation |
| **4 · Skills** | `skill_audit` | `workspace_path?`, `stale_days?`, `archive_days?` | Audit global & plugin skills (`active`, `stale`, `archive_candidate`, `never_used`) |
| **4 · Skills** | `skill_record_use` | `skill_name`, `skill_path?` | Manually record a skill invocation |
| **5 · Safety** | `memory_history` | `target?`, `workspace_path?`, `limit?` | Inspect versioned edit history from `memory_revisions` |
| **5 · Safety** | `memory_rollback` | `revision_id`, `conversation_id?` | Restore prior content and log a non-destructive rollback revision |
| **5 · Safety** | `memory_status` | `workspace_path?` | Render Markdown health dashboard (capacity bars, Auto-Review & vector stats) |
| **5 · Safety** | `memory_import` | `source_dir?`, `workspace_path?` | Import Hermes memories (`$HERMES_HOME`, `~/.hermes`, `%LOCALAPPDATA%`, `.hermes.md`; overflow -> Vault) |
| **5 · Safety** | `memory_export` | `dest_dir`, `workspace_path?` | Export curated memory back to portable Hermes Markdown |
| **5 · Review** | `review_queue` | `action` (`list\|mark\|candidates\|accept\|dismiss`), `status?`, `conversation_id?`, `candidate_id?`, `summary?`, `limit?` | Manage pending review sessions and accept/dismiss auto-extracted candidates |
| **Auto-Review** | `auto_review_config` | `action` (`get\|set`), `enabled?`, `mode?`, `provider?`, `model?`, `base_url?`, `api_key_env?`, `api_key?`, `auto_apply?`, `min_new_turns?`, `cooldown_sec?` | View or update automatic background review configuration (secrets masked) |
| **Auto-Review** | `auto_review_run` | `conversation_id?`, `workspace_path?`, `dry_run?`, `force?` | Run immediate automatic memory extraction & summarization |
| **Vector** | `semantic_config` | `action` (`get\|set\|test`), `mode?`, `model?`, `base_url?`, `api_key_env?`, `fts_weight?`, `semantic_weight?`, ... | View/update masked semantic vector config or test provider connectivity |
| **Vector** | `semantic_reindex` | `scope?` (`all\|vault\|sessions`), `limit?`, `force?` | Backfill or rebuild semantic embeddings for Vault notes and session turns |

**MCP Resources**: `memory://user`, `memory://global`, and `memory://status`.

### Lifecycle Hooks (`hooks.json`)

| Hook Event | Matcher | Timeout | Behavior |
| :--- | :--- | :---: | :--- |
| `SessionStart` | — | 10s | Renders and injects the frozen `[Hagemi Memory — Frozen Session Snapshot]` (`USER`, `MEMORY`, `PROJECT` + pending review count) |
| `PreInvocation` | — | 5s | Gated strictly on `invocationNum == 0`; injects a lightweight consolidation nudge every `nudge_interval_turns` turns |
| `PostToolUse` | `read_file` | 5s | Detects reads of `skills/<name>/SKILL.md` (user & plugin skills) and records usage in SQLite |
| `Stop` | — | 15s | Incrementally indexes new transcript turns into FTS5, enqueues review, and optionally spawns detached background auto-review (non-blocking); always returns `{"decision": "allow"}` |

## Installation & Quick Start

**Prerequisite**: Python 3.10+ available on `PATH` as `python` (zero pip or npm packages required).

### macOS / Linux

```bash
git clone https://github.com/lishi-J/antigravity-hagemi-memory.git ~/.gemini/config/plugins/hagemi-memory
```

### Windows (PowerShell One-Liner)

```powershell
git clone https://github.com/lishi-J/antigravity-hagemi-memory.git "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory"
```

Antigravity automatically discovers `plugin.json`, `hooks.json`, `mcp_config.json`, `sidecars/panel/`, `rules/AGENTS.md`, and bundled `skills/` on the next session (restart the desktop app to see **Hagemi Memory** immediately under **Plugins -> Installed** and the Aux Pane).

### Quick Usage

- **Default Hagemi Starter Memory**: Brand-new installs automatically seed `USER.md` once from [`templates/USER.default.md`](templates/USER.default.md) with a clean, generic Hagemi persona (zero personal data shipped, never overwrites an existing `USER.md`). Edit or remove it anytime in the sidebar or via MCP (`memory_replace` / `memory_remove`)—once removed or customized, it is never re-seeded; set `HAGEMI_MEMORY_NO_SEED=1` to disable automatic seeding.
- **Automatic operation**: Chat normally—your frozen snapshot loads at `SessionStart`, transcripts index at `Stop`, background auto-review extracts durable signals silently, and skill reads are tracked automatically.
- **Visual Aux Pane Sidebar**: Open [Hagemi Memory](sidecar://hagemi-memory/panel/) to edit curated entries, accept/dismiss auto-review candidates, run Hybrid recall, adjust capacity ceilings, or roll back revisions.
- **Bundled Skills**:
  - `memory-review`: Triage candidates, trigger `auto_review_run`, distill pending sessions, compress >85% stores to Vault, audit skills, and reindex vectors.
  - `memory-curator`: Audit global & plugin skills, migrate existing `$HERMES_HOME` / `.hermes.md` memories, or roll back revisions.
- **Standalone CLI (`scripts/review_runner.py`)**:
  ```powershell
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" status
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" digest --limit 10
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" auto-review
  python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory\scripts\review_runner.py" reindex --scope all
  ```

### Scheduled Background Consolidation via `/automation`

Pair the bundled `memory-review` skill with Antigravity's `/automation` scheduler (e.g. nightly at `21:00`) for deep end-of-day consolidation:

```text
Load and follow the `memory-review` skill from the `hagemi-memory` plugin.
Triage pending auto-review candidates (`review_queue(action="candidates")`), inspect pending conversations via `review_queue(action="list", status="pending")` and `session_get()` (or run `auto_review_run()`), extract durable user preferences (`user`), cross-project facts (`memory`), workspace conventions (`project`), and detailed notes (`vault_save`), compress any store above 85% capacity, run `skill_audit()` for recommendations, mark processed sessions reviewed, call `semantic_reindex(scope="all")` if semantic vector mode is enabled, and return a brief consolidation summary.
```

## Configuration

### Environment Variables & Data Directory Resolution

Memory files (`USER.md`, `MEMORY.md`, `projects/<workspace_id>/MEMORY.md`) and `state.db` resolve in strict priority order:

1. `HAGEMI_MEMORY_DATA_DIR` (highest priority; ideal for isolated tests or custom sync folders)
2. `HERMES_MEMORY_DATA_DIR` (backward-compatibility fallback)
3. `PLUGIN_DATA` (provided automatically by the Antigravity host runtime)
4. Default: `~/.gemini/memory/hagemi-memory` (Windows: `%USERPROFILE%\.gemini\memory\hagemi-memory`)

Optional migration, seeding & provider env vars: `HAGEMI_MEMORY_NO_SEED=1` (disable one-shot default starter memory seeding), `HERMES_HOME` (auto-detected by `memory_import`), `GEMINI_API_KEY`, `OPENAI_API_KEY`.

### `<data_dir>/config.json` (Live-Reloaded, Zero Restart)

Update via the sidebar UI, `memory_config`, `auto_review_config`, `semantic_config`, or edit `<data_dir>/config.json` directly (always prefer `api_key_env` over inline `api_key`; inline keys are masked in all responses):

```json
{
  "user_char_limit": 1375,
  "memory_char_limit": 2200,
  "project_char_limit": 2200,
  "nudge_interval_turns": 8,
  "skill_stale_days": 14,
  "skill_archive_days": 30,
  "entry_delimiter": "\n§\n",
  "pin_user_to_rules": true,
  "semantic": {
    "mode": "off",
    "model": "",
    "base_url": "",
    "api_key_env": "",
    "dim": 256,
    "timeout_sec": 8.0,
    "rrf_k": 60,
    "fts_weight": 0.5,
    "semantic_weight": 0.5,
    "min_similarity": 0.18,
    "embed_on_save": true
  },
  "auto_review": {
    "enabled": true,
    "mode": "heuristic",
    "provider": "gemini",
    "model": "",
    "base_url": "",
    "api_key_env": "",
    "auto_apply": false,
    "min_new_turns": 2,
    "cooldown_sec": 120,
    "timeout_sec": 25.0,
    "max_messages": 24
  }
}
```

**Example — Enable Side-Model Silent Auto-Review (Gemini) + Local Ollama Semantic Vectors:**

```json
{
  "semantic": {
    "mode": "ollama",
    "model": "nomic-embed-text",
    "base_url": "http://127.0.0.1:11434"
  },
  "auto_review": {
    "enabled": true,
    "mode": "llm_api",
    "provider": "gemini",
    "model": "gemini-2.5-flash",
    "api_key_env": "GEMINI_API_KEY",
    "auto_apply": true,
    "min_new_turns": 2,
    "cooldown_sec": 120
  }
}
```

## Project Structure

```text
hagemi-memory/
├── plugin.json                     # Antigravity plugin manifest (v1.0.0)
├── mcp_config.json                 # MCP server entry (hagemi-memory)
├── hooks.json                      # Lifecycle hooks (SessionStart, PreInvocation, PostToolUse, Stop)
├── .gitignore                      # Excludes local DBs, caches, personal memory files & secrets
├── sidecars/
│   └── panel/
│       ├── sidecar.json            # Aux Pane sidecar UI manifest
│       ├── server.py               # Zero-dep local HTTP JSON API (/api/limits, /api/auto-review/*, etc.)
│       └── index.html              # Bilingual CN/EN 4-tab sidebar UI (zero node_modules, zero CDN)
├── rules/
│   └── AGENTS.md                   # Global 5-layer memory, routing, auto-review & hybrid recall rules
├── templates/
│   └── USER.default.md             # Clean generic Hagemi starter memory seeded once on fresh installs (zero personal data)
├── skills/
│   ├── memory-review/
│   │   └── SKILL.md                # Candidate triage, auto-review & /automation consolidation runbook
│   └── memory-curator/
│       └── SKILL.md                # User & plugin skill audit, Hermes migration & rollback runbook
├── scripts/
│   ├── __init__.py                 # Package marker
│   ├── config.py                   # Data dir resolution, MemoryConfig, SemanticConfig & AutoReviewConfig
│   ├── security.py                 # Prompt injection, invisible Unicode & secret scanner
│   ├── cjk.py                      # CJK bigram/unigram + English FTS5 tokenizer & safe query builder
│   ├── semantic.py                 # Zero-dep embedding providers (ollama/gemini/openai/local_hash) & RRF
│   ├── db.py                       # SQLite WAL + FTS5 + float32 vectors + review_candidates + plugin skill discovery
│   ├── store.py                    # Dynamic-reload §-delimited store, frozen snapshot & HERMES_HOME import
│   ├── auto_review.py              # Detached background extractor & summarizer (heuristic / llm_api / agy_cli)
│   ├── mcp_server.py               # Zero-dependency stdio JSON-RPC 2.0 MCP server (22 tools, 3 resources)
│   ├── hook_handler.py             # Fail-open AGY lifecycle hook dispatcher
│   └── review_runner.py            # Standalone CLI (status, digest, auto-review, import, export, index, reindex)
├── tests/
│   └── test_hagemi_memory.py       # Isolated unit, auto-review, hook, MCP stdio & sidecar E2E test suite
├── assets/
│   ├── logo.png                    # High-res 512x512 transparent plugin icon
│   └── logo.svg                    # Theme-adaptive vector fallback icon
├── LICENSE                         # MIT License
├── README.md                       # English documentation
└── README.zh-CN.md                 # Simplified Chinese documentation
```

## Uninstall

Disable or uninstall from Antigravity's **Plugins -> Installed** page, or remove the plugin folder directly:

```powershell
# Windows (PowerShell)
Remove-Item -Recurse -Force "$env:USERPROFILE\.gemini\config\plugins\hagemi-memory"
```

```bash
# macOS / Linux
rm -rf ~/.gemini/config/plugins/hagemi-memory
```

> Your persisted memory data in `~/.gemini/memory/hagemi-memory` (or `plugin_data/hagemi-memory`) is kept safe by default. Delete that folder only if you also wish to erase stored memories and session indexes.

## License

[MIT](LICENSE) © 2026 lishi-J
