---
name: memory-curator
description: >-
  Audits and curates Antigravity user and plugin skills (patching stale skills
  or archiving unused ones), migrates memories bidirectionally with Hermes Agent
  ($HERMES_HOME, ~/.hermes/memories, or .hermes.md), and inspects revision
  history to roll back curated Hagemi Memory changes.
---

# Hagemi Memory Curator: Skill Lifecycle, Migration & Rollback

Use this runbook for three curation workflows in `hagemi-memory`: (1) auditing and evolving skills across user and plugin directories, (2) importing/exporting Hermes Agent memory files, and (3) inspecting and rolling back curated memory revisions.

## Workflow A: Skill Lifecycle Curation

1. **Run the audit**:
   Call `skill_audit()` (optionally pass `workspace_path`, `stale_days=14`, `archive_days=30`).
   - `skill_audit()` automatically discovers **both** global user skills in `~/.gemini/config/skills/` **and** installed plugin skills in `~/.gemini/config/plugins/*/skills/` (including `memory-review` and `memory-curator`), deduplicating by resolved `SKILL.md` path and joining against `PostToolUse` read counts.
2. **Classify findings**:
   - `active` (used within 14 days): Healthy. Check if any instructions or paths drifted and need a small patch.
   - `stale` (>14 days, <=30 days): Ask the user whether the skill is still relevant, needs clearer trigger wording in its `description`, or should be left alone.
   - `archive_candidate` (>30 days): For user-owned skills under `~/.gemini/config/skills/`, recommend moving the skill directory to `~/.gemini/config/skills/_archived/<skill_name>/` so it stops consuming customization budget while remaining recoverable. For plugin-bundled skills under `~/.gemini/config/plugins/`, recommend disabling or updating the parent plugin rather than moving files inside the plugin folder.
   - `never_used`: Determine whether it is newly installed/created, poorly triggered (weak frontmatter `description`), or redundant.
3. **Present a concrete curation plan before moving files**:
   - Group recommendations into **Patch**, **Keep**, and **Archive** (clearly noting whether each skill is user-owned or plugin-bundled).
   - Never delete or move user skill directories without explicit confirmation.
   - When archiving an approved user skill, move the entire folder cleanly to `~/.gemini/config/skills/_archived/<skill_name>/` (preserve all files).
   - If you manually verify or invoke a skill outside `read_file` tracking, record usage with `skill_record_use(skill_name="...", skill_path="...")`.

## Workflow B: Hermes Agent Migration (Import & Export)

### Importing from Hermes Agent
When `source_dir` is omitted, `memory_import` auto-detects sources in priority order:
- `$HERMES_HOME/memories` (or `$HERMES_HOME` directly if `USER.md` / `MEMORY.md` live at its root)
- `~/.hermes/memories`
- Windows `%LOCALAPPDATA%/hermes/memories`
- Workspace `<workspace>/.hermes.md` (when `workspace_path` is provided)

1. Check current baseline and capacity ceilings with `memory_status(workspace_path=...)`.
2. Call `memory_import(source_dir="<optional_path>", workspace_path="<optional_workspace>")`.
   - `memory_import` splits Markdown entries, runs the security scanner (blocking secrets, prompt injection, and invisible Unicode), honors your live curated limits configured via `memory_config`, and automatically overflows excess entries into the **Long-Term Vault** instead of silently truncating them.
3. Review the returned import report carefully:
   - Resolved `source_dir` and imported entries per target (`user`, `memory`, `project`)
   - Overflowed entries saved to Vault
   - Skipped duplicates or security-blocked entries
4. Run `memory_status(workspace_path=...)` and `memory_read(target="all", workspace_path=...)` to verify the migrated state. If curated stores are >85% full after import, run the compression steps in `memory-review` or raise ceilings via `memory_config`.

### Exporting Back to Hermes Format
1. Confirm the target export directory with the user (e.g., `~/.hermes/memories` or a backup folder).
2. Call `memory_export(dest_dir="<target_dir>", workspace_path="<optional_workspace>")`.
3. Confirm the written files and byte/entry counts reported by `memory_export`.

> **CLI equivalents**:
> - `python -X utf8 ~/.gemini/config/plugins/hagemi-memory/scripts/review_runner.py import [--source DIR] [--workspace PATH]`
> - `python -X utf8 ~/.gemini/config/plugins/hagemi-memory/scripts/review_runner.py export --dest DIR [--workspace PATH]`

## Workflow C: Revision History & Rollback

Every `memory_add`, `memory_replace`, `memory_remove`, `memory_rollback`, sidebar edit, and `auto_review` apply records a full snapshot in SQLite (`memory_revisions`).

1. **Inspect history**:
   Call `memory_history(target="user"|"memory"|"project", workspace_path=..., limit=20)` (omit `target` to see recent changes across all stores).
2. **Identify the target revision**:
   Show the user the revision `id`, `target`, `reason` (e.g., `manual`, `memory-review`, `auto_review`, `sidebar`), timestamp, and a crisp diff summary of `old_content` vs `new_content`.
3. **Execute rollback**:
   - Confirm the `revision_id` with the user if reverting multiple recent updates.
   - Call `memory_rollback(revision_id=<id>)` to restore the target store to that revision's `old_content`.
   - Rollback is non-destructive: it logs a brand-new rollback revision so any undo can itself be audited or reversed.
4. **Verify**:
   Call `memory_read(target="<target>", workspace_path=...)` and `memory_status(workspace_path=...)` to confirm the restored content and character usage.

## Verification Checklist

- [ ] Skill archive/patch actions were explicitly approved before modifying files on disk, and plugin-bundled skills were not moved out of their plugin directory.
- [ ] Post-import/export or post-rollback state was verified with `memory_status()` and `memory_read()`.
- [ ] Any security-blocked or Vault-overflowed entries during migration were clearly reported to the user.
