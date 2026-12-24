"""Configuration, semantic vector config, auto-review config, data directory, and workspace ID helpers."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_USER_CHAR_LIMIT = 1375
DEFAULT_MEMORY_CHAR_LIMIT = 2200
DEFAULT_PROJECT_CHAR_LIMIT = 2200
DEFAULT_NUDGE_INTERVAL_TURNS = 8
DEFAULT_SKILL_STALE_DAYS = 14
DEFAULT_SKILL_ARCHIVE_DAYS = 30
DEFAULT_ENTRY_DELIMITER = "\n§\n"
DEFAULT_PIN_USER_TO_RULES = True

VALID_SEMANTIC_MODES = ("off", "local_hash", "ollama", "openai", "gemini")

DEFAULT_SEMANTIC_MODELS: dict[str, str] = {
    "off": "",
    "local_hash": "char-ngram-256",
    "ollama": "nomic-embed-text",
    "openai": "text-embedding-3-small",
    "gemini": "gemini-embedding-001",
}

DEFAULT_SEMANTIC_BASE_URLS: dict[str, str] = {
    "off": "",
    "local_hash": "",
    "ollama": "http://127.0.0.1:11434",
    "openai": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
}

DEFAULT_SEMANTIC_API_KEY_ENVS: dict[str, str] = {
    "off": "",
    "local_hash": "",
    "ollama": "",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
}

VALID_AUTO_REVIEW_MODES = ("off", "heuristic", "llm_api", "agy_cli")
VALID_AUTO_REVIEW_PROVIDERS = ("gemini", "openai", "ollama")

DEFAULT_AUTO_REVIEW_MODELS: dict[str, str] = {
    "gemini": "gemini-2.5-flash",
    "openai": "gpt-4o-mini",
    "ollama": "qwen2.5:7b",
}

DEFAULT_AUTO_REVIEW_BASE_URLS: dict[str, str] = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openai": "https://api.openai.com/v1",
    "ollama": "http://127.0.0.1:11434",
}

DEFAULT_AUTO_REVIEW_API_KEY_ENVS: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "ollama": "",
}

_MASKED_KEY_SENTINELS = {"***", "••••••••", "(saved)"}
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format (Z suffix)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(ts: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_data_dir() -> Path:
    """Resolve and ensure the Hagemi Memory persistent data directory exists.

    Priority:
      1. HAGEMI_MEMORY_DATA_DIR environment variable
      2. HERMES_MEMORY_DATA_DIR environment variable (backwards compatibility)
      3. PLUGIN_DATA environment variable
      4. ~/.gemini/memory/hagemi-memory
    """
    env_dir = (
        os.environ.get("HAGEMI_MEMORY_DATA_DIR", "").strip()
        or os.environ.get("HERMES_MEMORY_DATA_DIR", "").strip()
        or os.environ.get("PLUGIN_DATA", "").strip()
    )
    if env_dir:
        data_dir = Path(os.path.expanduser(env_dir))
    else:
        data_dir = Path.home() / ".gemini" / "memory" / "hagemi-memory"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def _is_under_temp_dir(path: Path) -> bool:
    """Return True if path resides inside any system temp directory."""
    try:
        target = os.path.normcase(os.path.realpath(os.path.abspath(str(path))))
    except OSError:
        target = os.path.normcase(os.path.abspath(str(path)))

    temp_roots: set[str] = set()
    for cand in (
        tempfile.gettempdir(),
        os.environ.get("TMP", ""),
        os.environ.get("TEMP", ""),
        os.environ.get("TMPDIR", ""),
    ):
        raw = (cand or "").strip()
        if not raw:
            continue
        try:
            temp_roots.add(os.path.normcase(os.path.realpath(os.path.abspath(raw))))
        except OSError:
            temp_roots.add(os.path.normcase(os.path.abspath(raw)))

    for root in temp_roots:
        try:
            if os.path.commonpath([target, root]) == root:
                return True
        except ValueError:
            continue
    return False


def default_user_rule_path(data_dir: Path | str | None = None) -> Path | None:
    """Resolve the local gitignored <user_rules> mirror path for USER.md.

    Priority:
      1. HAGEMI_MEMORY_USER_RULE_PATH env var ('off'/'none'/'false'/'0'/'disabled' -> None)
      2. PLUGIN_ROOT / 'rules' / 'USER_PROFILE.local.md', ONLY when data_dir is NOT
         under the system temp dir (preventing isolated unit tests from mutating live rules).
    """
    env_override = os.environ.get("HAGEMI_MEMORY_USER_RULE_PATH", "").strip()
    if env_override:
        if env_override.lower() in ("off", "none", "false", "0", "disabled"):
            return None
        return Path(os.path.expanduser(env_override))

    base_dir = Path(data_dir) if data_dir is not None else get_data_dir()
    if _is_under_temp_dir(base_dir):
        return None
    return PLUGIN_ROOT / "rules" / "USER_PROFILE.local.md"


@dataclasses.dataclass
class SemanticConfig:
    """Optional Semantic Vector Layer & Hybrid RRF configuration."""

    mode: str = "off"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    dim: int = 256
    timeout_sec: float = 8.0
    rrf_k: int = 60
    fts_weight: float = 0.5
    semantic_weight: float = 0.5
    min_similarity: float = 0.18
    embed_on_save: bool = True

    def is_enabled(self) -> bool:
        """Return True when semantic embeddings are active."""
        return self.mode in VALID_SEMANTIC_MODES and self.mode != "off"

    def effective_model(self) -> str:
        """Resolve model name with per-mode sensible defaults."""
        explicit = (self.model or "").strip()
        if explicit:
            return explicit
        if self.mode == "local_hash":
            return f"char-ngram-{self.dim}"
        return DEFAULT_SEMANTIC_MODELS.get(self.mode, "")

    def effective_base_url(self) -> str:
        """Resolve provider base URL with per-mode defaults (no trailing slash)."""
        explicit = (self.base_url or "").strip()
        url = explicit or DEFAULT_SEMANTIC_BASE_URLS.get(self.mode, "")
        return url.rstrip("/")

    def effective_api_key_env(self) -> str:
        """Resolve environment variable name used for API key lookup."""
        explicit = (self.api_key_env or "").strip()
        if explicit:
            return explicit
        return DEFAULT_SEMANTIC_API_KEY_ENVS.get(self.mode, "")

    def resolve_api_key(self) -> tuple[str, str]:
        """Resolve (api_key_value, source) where source is 'env', 'config', or 'none'.

        Precedence:
          1. Explicit api_key_env environment variable (if set and non-empty)
          2. Inline api_key in config.json (if set and non-empty)
          3. Mode default env var (OPENAI_API_KEY / GEMINI_API_KEY)
        """
        explicit_env = (self.api_key_env or "").strip()
        if explicit_env:
            env_val = os.environ.get(explicit_env, "").strip()
            if env_val:
                return env_val, "env"

        inline = (self.api_key or "").strip()
        if inline:
            return inline, "config"

        default_env = DEFAULT_SEMANTIC_API_KEY_ENVS.get(self.mode, "")
        if default_env:
            env_val = os.environ.get(default_env, "").strip()
            if env_val:
                return env_val, "env"

        return "", "none"

    def model_key(self) -> str:
        """Stable identifier isolating vector spaces per provider+model."""
        if not self.is_enabled():
            return ""
        return f"{self.mode}:{self.effective_model()}"


@dataclasses.dataclass
class AutoReviewConfig:
    """Automatic background memory recognition & summarization configuration."""

    enabled: bool = True
    mode: str = "heuristic"
    provider: str = "gemini"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    auto_apply: bool = False
    min_new_turns: int = 2
    cooldown_sec: int = 120
    timeout_sec: float = 25.0
    max_messages: int = 24

    def is_active(self) -> bool:
        """Return True when automatic background review is enabled and mode != 'off'."""
        return (
            bool(self.enabled)
            and self.mode in VALID_AUTO_REVIEW_MODES
            and self.mode != "off"
        )

    def effective_model(self) -> str:
        """Resolve LLM reviewer model name with per-provider sensible defaults."""
        explicit = (self.model or "").strip()
        if explicit:
            return explicit
        return DEFAULT_AUTO_REVIEW_MODELS.get(self.provider, "")

    def effective_base_url(self) -> str:
        """Resolve LLM reviewer provider base URL (no trailing slash)."""
        explicit = (self.base_url or "").strip()
        url = explicit or DEFAULT_AUTO_REVIEW_BASE_URLS.get(self.provider, "")
        return url.rstrip("/")

    def effective_api_key_env(self) -> str:
        """Resolve environment variable name used for LLM API key lookup."""
        explicit = (self.api_key_env or "").strip()
        if explicit:
            return explicit
        return DEFAULT_AUTO_REVIEW_API_KEY_ENVS.get(self.provider, "")

    def resolve_api_key(self) -> tuple[str, str]:
        """Resolve (api_key_value, source) where source is 'env', 'config', or 'none'."""
        explicit_env = (self.api_key_env or "").strip()
        if explicit_env:
            env_val = os.environ.get(explicit_env, "").strip()
            if env_val:
                return env_val, "env"

        inline = (self.api_key or "").strip()
        if inline:
            return inline, "config"

        default_env = DEFAULT_AUTO_REVIEW_API_KEY_ENVS.get(self.provider, "")
        if default_env:
            env_val = os.environ.get(default_env, "").strip()
            if env_val:
                return env_val, "env"

        return "", "none"


@dataclasses.dataclass
class MemoryConfig:
    """Runtime configuration for Hagemi Memory."""

    user_char_limit: int = DEFAULT_USER_CHAR_LIMIT
    memory_char_limit: int = DEFAULT_MEMORY_CHAR_LIMIT
    project_char_limit: int = DEFAULT_PROJECT_CHAR_LIMIT
    nudge_interval_turns: int = DEFAULT_NUDGE_INTERVAL_TURNS
    skill_stale_days: int = DEFAULT_SKILL_STALE_DAYS
    skill_archive_days: int = DEFAULT_SKILL_ARCHIVE_DAYS
    entry_delimiter: str = DEFAULT_ENTRY_DELIMITER
    pin_user_to_rules: bool = DEFAULT_PIN_USER_TO_RULES
    semantic: SemanticConfig = dataclasses.field(default_factory=SemanticConfig)
    auto_review: AutoReviewConfig = dataclasses.field(default_factory=AutoReviewConfig)

    def limit_for(self, target: str) -> int:
        """Return character ceiling for a curated memory target."""
        key = target.strip().lower()
        if key == "user":
            return self.user_char_limit
        if key == "memory":
            return self.memory_char_limit
        if key == "project":
            return self.project_char_limit
        raise ValueError(f"Unknown memory target: {target!r}")

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable dict representation."""
        return dataclasses.asdict(self)


def _positive_int(
    value: Any,
    default: int,
    *,
    min_val: int = 1,
    max_val: int | None = None,
) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            iv = int(value)
        except (TypeError, ValueError):
            return default
        if iv >= min_val:
            return min(iv, max_val) if max_val is not None else iv
    return default


def _float_in_range(
    value: Any,
    default: float,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        fv = float(value)
        if min_val is not None and fv < min_val:
            return default
        if max_val is not None and fv > max_val:
            return default
        return fv
    return default


def _parse_semantic_dict(raw_sem: Any) -> SemanticConfig:
    sem = SemanticConfig()
    if not isinstance(raw_sem, dict):
        return sem

    raw_mode = raw_sem.get("mode")
    if isinstance(raw_mode, str):
        norm_mode = raw_mode.strip().lower()
        if norm_mode in VALID_SEMANTIC_MODES:
            sem.mode = norm_mode

    if isinstance(raw_sem.get("model"), str):
        sem.model = raw_sem["model"].strip()
    if isinstance(raw_sem.get("base_url"), str):
        sem.base_url = raw_sem["base_url"].strip()
    if isinstance(raw_sem.get("api_key"), str):
        sem.api_key = raw_sem["api_key"].strip()
    if isinstance(raw_sem.get("api_key_env"), str):
        sem.api_key_env = raw_sem["api_key_env"].strip()

    sem.dim = _positive_int(raw_sem.get("dim"), sem.dim, min_val=16, max_val=4096)
    sem.timeout_sec = _float_in_range(
        raw_sem.get("timeout_sec"), sem.timeout_sec, min_val=0.2, max_val=120.0
    )
    sem.rrf_k = _positive_int(raw_sem.get("rrf_k"), sem.rrf_k, min_val=1, max_val=1000)
    sem.fts_weight = _float_in_range(
        raw_sem.get("fts_weight"), sem.fts_weight, min_val=0.0, max_val=10.0
    )
    sem.semantic_weight = _float_in_range(
        raw_sem.get("semantic_weight"), sem.semantic_weight, min_val=0.0, max_val=10.0
    )
    sem.min_similarity = _float_in_range(
        raw_sem.get("min_similarity"), sem.min_similarity, min_val=-1.0, max_val=1.0
    )
    if isinstance(raw_sem.get("embed_on_save"), bool):
        sem.embed_on_save = raw_sem["embed_on_save"]

    return sem


def _parse_auto_review_dict(raw_ar: Any) -> AutoReviewConfig:
    ar = AutoReviewConfig()
    if not isinstance(raw_ar, dict):
        return ar

    if isinstance(raw_ar.get("enabled"), bool):
        ar.enabled = raw_ar["enabled"]

    raw_mode = raw_ar.get("mode")
    if isinstance(raw_mode, str):
        norm_mode = raw_mode.strip().lower()
        if norm_mode in VALID_AUTO_REVIEW_MODES:
            ar.mode = norm_mode

    raw_provider = raw_ar.get("provider")
    if isinstance(raw_provider, str):
        norm_prov = raw_provider.strip().lower()
        if norm_prov in VALID_AUTO_REVIEW_PROVIDERS:
            ar.provider = norm_prov

    if isinstance(raw_ar.get("model"), str):
        ar.model = raw_ar["model"].strip()
    if isinstance(raw_ar.get("base_url"), str):
        ar.base_url = raw_ar["base_url"].strip()
    if isinstance(raw_ar.get("api_key"), str):
        ar.api_key = raw_ar["api_key"].strip()
    if isinstance(raw_ar.get("api_key_env"), str):
        ar.api_key_env = raw_ar["api_key_env"].strip()

    if isinstance(raw_ar.get("auto_apply"), bool):
        ar.auto_apply = raw_ar["auto_apply"]

    ar.min_new_turns = _positive_int(
        raw_ar.get("min_new_turns"), ar.min_new_turns, min_val=1, max_val=50
    )
    ar.cooldown_sec = _positive_int(
        raw_ar.get("cooldown_sec"), ar.cooldown_sec, min_val=0, max_val=86400
    )
    ar.timeout_sec = _float_in_range(
        raw_ar.get("timeout_sec"), ar.timeout_sec, min_val=1.0, max_val=180.0
    )
    ar.max_messages = _positive_int(
        raw_ar.get("max_messages"), ar.max_messages, min_val=2, max_val=100
    )
    return ar


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write UTF-8 JSON to disk via sibling temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as f:
            f.write(text)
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


def load_config(data_dir: Path | str | None = None) -> MemoryConfig:
    """Load MemoryConfig, merging optional <data_dir>/config.json overrides."""
    base_dir = Path(data_dir) if data_dir is not None else get_data_dir()
    cfg = MemoryConfig()
    config_file = base_dir / "config.json"
    if not config_file.is_file():
        return cfg

    try:
        raw = config_file.read_text(encoding="utf-8")
        overrides = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return cfg

    if not isinstance(overrides, dict):
        return cfg

    cfg.user_char_limit = _positive_int(
        overrides.get("user_char_limit"), cfg.user_char_limit
    )
    cfg.memory_char_limit = _positive_int(
        overrides.get("memory_char_limit"), cfg.memory_char_limit
    )
    cfg.project_char_limit = _positive_int(
        overrides.get("project_char_limit"), cfg.project_char_limit
    )
    cfg.nudge_interval_turns = _positive_int(
        overrides.get("nudge_interval_turns"), cfg.nudge_interval_turns
    )
    cfg.skill_stale_days = _positive_int(
        overrides.get("skill_stale_days"), cfg.skill_stale_days
    )
    cfg.skill_archive_days = _positive_int(
        overrides.get("skill_archive_days"), cfg.skill_archive_days
    )
    delim = overrides.get("entry_delimiter")
    if isinstance(delim, str) and delim:
        cfg.entry_delimiter = delim

    if isinstance(overrides.get("pin_user_to_rules"), bool):
        cfg.pin_user_to_rules = overrides["pin_user_to_rules"]

    if "semantic" in overrides:
        cfg.semantic = _parse_semantic_dict(overrides.get("semantic"))

    if "auto_review" in overrides:
        cfg.auto_review = _parse_auto_review_dict(overrides.get("auto_review"))

    return cfg


def save_config(
    updates: dict[str, Any],
    data_dir: Path | str | None = None,
) -> MemoryConfig:
    """Atomically merge updates into <data_dir>/config.json and return the updated MemoryConfig.

    Deep-merges nested ``semantic`` and ``auto_review`` dicts and preserves any
    existing inline ``api_key`` whenever incoming ``api_key`` is omitted, ``None``,
    or a masked sentinel such as ``"***"``.
    """
    if not isinstance(updates, dict):
        raise ValueError("updates must be a dict")

    base_dir = Path(data_dir) if data_dir is not None else get_data_dir()
    base_dir.mkdir(parents=True, exist_ok=True)
    config_file = base_dir / "config.json"

    existing: dict[str, Any] = {}
    if config_file.is_file():
        try:
            loaded = json.loads(config_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}

    merged: dict[str, Any] = dict(existing)

    # Top-level scalar overrides
    for int_key in (
        "user_char_limit",
        "memory_char_limit",
        "project_char_limit",
        "nudge_interval_turns",
        "skill_stale_days",
        "skill_archive_days",
    ):
        if int_key in updates and updates[int_key] is not None:
            val = updates[int_key]
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                raise ValueError(f"{int_key} must be a positive integer")
            merged[int_key] = val

    if "entry_delimiter" in updates and updates["entry_delimiter"] is not None:
        delim = updates["entry_delimiter"]
        if not isinstance(delim, str) or not delim:
            raise ValueError("entry_delimiter must be a non-empty string")
        merged["entry_delimiter"] = delim

    if "pin_user_to_rules" in updates and updates["pin_user_to_rules"] is not None:
        pin_val = updates["pin_user_to_rules"]
        if not isinstance(pin_val, bool):
            raise ValueError("pin_user_to_rules must be a boolean")
        merged["pin_user_to_rules"] = pin_val

    # Deep-merge nested semantic dict
    if "semantic" in updates and updates["semantic"] is not None:
        incoming_sem = updates["semantic"]
        if not isinstance(incoming_sem, dict):
            raise ValueError("semantic must be a dict")

        prev_sem = existing.get("semantic")
        sem_merged: dict[str, Any] = dict(prev_sem) if isinstance(prev_sem, dict) else {}

        if "mode" in incoming_sem and incoming_sem["mode"] is not None:
            mode_val = str(incoming_sem["mode"]).strip().lower()
            if mode_val not in VALID_SEMANTIC_MODES:
                raise ValueError(
                    f"Invalid semantic mode {mode_val!r}; allowed: {', '.join(VALID_SEMANTIC_MODES)}"
                )
            sem_merged["mode"] = mode_val

        for str_key in ("model", "base_url", "api_key_env"):
            if str_key in incoming_sem and incoming_sem[str_key] is not None:
                sem_merged[str_key] = str(incoming_sem[str_key]).strip()

        if "api_key" in incoming_sem:
            raw_key = incoming_sem["api_key"]
            if raw_key is not None:
                key_str = str(raw_key).strip()
                if key_str not in _MASKED_KEY_SENTINELS:
                    sem_merged["api_key"] = key_str

        if "dim" in incoming_sem and incoming_sem["dim"] is not None:
            dim_val = incoming_sem["dim"]
            if isinstance(dim_val, bool):
                raise ValueError("dim must be an integer between 16 and 4096")
            dim_int = int(dim_val)
            if dim_int < 16 or dim_int > 4096:
                raise ValueError("dim must be between 16 and 4096")
            sem_merged["dim"] = dim_int

        if "timeout_sec" in incoming_sem and incoming_sem["timeout_sec"] is not None:
            t_val = incoming_sem["timeout_sec"]
            if isinstance(t_val, bool):
                raise ValueError("timeout_sec must be a number")
            t_flt = float(t_val)
            if t_flt < 0.2 or t_flt > 120.0:
                raise ValueError("timeout_sec must be between 0.2 and 120.0")
            sem_merged["timeout_sec"] = t_flt

        if "rrf_k" in incoming_sem and incoming_sem["rrf_k"] is not None:
            k_val = incoming_sem["rrf_k"]
            if isinstance(k_val, bool):
                raise ValueError("rrf_k must be an integer")
            k_int = int(k_val)
            if k_int < 1 or k_int > 1000:
                raise ValueError("rrf_k must be between 1 and 1000")
            sem_merged["rrf_k"] = k_int

        for wt_key in ("fts_weight", "semantic_weight"):
            if wt_key in incoming_sem and incoming_sem[wt_key] is not None:
                w_val = incoming_sem[wt_key]
                if isinstance(w_val, bool):
                    raise ValueError(f"{wt_key} must be a number")
                w_flt = float(w_val)
                if w_flt < 0.0 or w_flt > 10.0:
                    raise ValueError(f"{wt_key} must be between 0.0 and 10.0")
                sem_merged[wt_key] = w_flt

        if "min_similarity" in incoming_sem and incoming_sem["min_similarity"] is not None:
            ms_val = incoming_sem["min_similarity"]
            if isinstance(ms_val, bool):
                raise ValueError("min_similarity must be a number")
            ms_flt = float(ms_val)
            if ms_flt < -1.0 or ms_flt > 1.0:
                raise ValueError("min_similarity must be between -1.0 and 1.0")
            sem_merged["min_similarity"] = ms_flt

        if "embed_on_save" in incoming_sem and incoming_sem["embed_on_save"] is not None:
            if not isinstance(incoming_sem["embed_on_save"], bool):
                raise ValueError("embed_on_save must be a boolean")
            sem_merged["embed_on_save"] = incoming_sem["embed_on_save"]

        merged["semantic"] = sem_merged

    # Deep-merge nested auto_review dict
    if "auto_review" in updates and updates["auto_review"] is not None:
        incoming_ar = updates["auto_review"]
        if not isinstance(incoming_ar, dict):
            raise ValueError("auto_review must be a dict")

        prev_ar = existing.get("auto_review")
        ar_merged: dict[str, Any] = dict(prev_ar) if isinstance(prev_ar, dict) else {}

        if "enabled" in incoming_ar and incoming_ar["enabled"] is not None:
            if not isinstance(incoming_ar["enabled"], bool):
                raise ValueError("auto_review.enabled must be a boolean")
            ar_merged["enabled"] = incoming_ar["enabled"]

        if "mode" in incoming_ar and incoming_ar["mode"] is not None:
            mode_val = str(incoming_ar["mode"]).strip().lower()
            if mode_val not in VALID_AUTO_REVIEW_MODES:
                raise ValueError(
                    f"Invalid auto_review mode {mode_val!r}; allowed: {', '.join(VALID_AUTO_REVIEW_MODES)}"
                )
            ar_merged["mode"] = mode_val

        if "provider" in incoming_ar and incoming_ar["provider"] is not None:
            prov_val = str(incoming_ar["provider"]).strip().lower()
            if prov_val not in VALID_AUTO_REVIEW_PROVIDERS:
                raise ValueError(
                    f"Invalid auto_review provider {prov_val!r}; allowed: {', '.join(VALID_AUTO_REVIEW_PROVIDERS)}"
                )
            ar_merged["provider"] = prov_val

        for str_key in ("model", "base_url", "api_key_env"):
            if str_key in incoming_ar and incoming_ar[str_key] is not None:
                ar_merged[str_key] = str(incoming_ar[str_key]).strip()

        if "api_key" in incoming_ar:
            raw_key = incoming_ar["api_key"]
            if raw_key is not None:
                key_str = str(raw_key).strip()
                if key_str not in _MASKED_KEY_SENTINELS:
                    ar_merged["api_key"] = key_str

        if "auto_apply" in incoming_ar and incoming_ar["auto_apply"] is not None:
            if not isinstance(incoming_ar["auto_apply"], bool):
                raise ValueError("auto_review.auto_apply must be a boolean")
            ar_merged["auto_apply"] = incoming_ar["auto_apply"]

        if "min_new_turns" in incoming_ar and incoming_ar["min_new_turns"] is not None:
            val = incoming_ar["min_new_turns"]
            if isinstance(val, bool):
                raise ValueError("min_new_turns must be an integer between 1 and 50")
            iv = int(val)
            if iv < 1 or iv > 50:
                raise ValueError("min_new_turns must be between 1 and 50")
            ar_merged["min_new_turns"] = iv

        if "cooldown_sec" in incoming_ar and incoming_ar["cooldown_sec"] is not None:
            val = incoming_ar["cooldown_sec"]
            if isinstance(val, bool):
                raise ValueError("cooldown_sec must be an integer between 0 and 86400")
            iv = int(val)
            if iv < 0 or iv > 86400:
                raise ValueError("cooldown_sec must be between 0 and 86400")
            ar_merged["cooldown_sec"] = iv

        if "timeout_sec" in incoming_ar and incoming_ar["timeout_sec"] is not None:
            val = incoming_ar["timeout_sec"]
            if isinstance(val, bool):
                raise ValueError("timeout_sec must be a number between 1.0 and 180.0")
            fv = float(val)
            if fv < 1.0 or fv > 180.0:
                raise ValueError("timeout_sec must be between 1.0 and 180.0")
            ar_merged["timeout_sec"] = fv

        if "max_messages" in incoming_ar and incoming_ar["max_messages"] is not None:
            val = incoming_ar["max_messages"]
            if isinstance(val, bool):
                raise ValueError("max_messages must be an integer between 2 and 100")
            iv = int(val)
            if iv < 2 or iv > 100:
                raise ValueError("max_messages must be between 2 and 100")
            ar_merged["max_messages"] = iv

        merged["auto_review"] = ar_merged

    _atomic_write_json(config_file, merged)
    return load_config(base_dir)


def public_semantic_dict(cfg: MemoryConfig | SemanticConfig) -> dict[str, Any]:
    """Return a public/API-safe view of SemanticConfig that NEVER exposes plaintext api_key."""
    sem = cfg.semantic if isinstance(cfg, MemoryConfig) else cfg
    resolved_key, key_source = sem.resolve_api_key()
    return {
        "mode": sem.mode,
        "enabled": sem.is_enabled(),
        "model": sem.model,
        "effective_model": sem.effective_model(),
        "base_url": sem.base_url,
        "effective_base_url": sem.effective_base_url(),
        "api_key_env": sem.api_key_env,
        "effective_api_key_env": sem.effective_api_key_env(),
        "has_api_key": bool(resolved_key),
        "api_key_source": key_source,
        "model_key": sem.model_key(),
        "dim": sem.dim,
        "timeout_sec": sem.timeout_sec,
        "rrf_k": sem.rrf_k,
        "fts_weight": sem.fts_weight,
        "semantic_weight": sem.semantic_weight,
        "min_similarity": sem.min_similarity,
        "embed_on_save": sem.embed_on_save,
    }


def public_auto_review_dict(cfg: MemoryConfig | AutoReviewConfig) -> dict[str, Any]:
    """Return a public/API-safe view of AutoReviewConfig that NEVER exposes plaintext api_key."""
    ar = cfg.auto_review if isinstance(cfg, MemoryConfig) else cfg
    resolved_key, key_source = ar.resolve_api_key()
    return {
        "enabled": bool(ar.enabled),
        "active": ar.is_active(),
        "mode": ar.mode,
        "provider": ar.provider,
        "model": ar.model,
        "effective_model": ar.effective_model(),
        "base_url": ar.base_url,
        "effective_base_url": ar.effective_base_url(),
        "api_key_env": ar.api_key_env,
        "effective_api_key_env": ar.effective_api_key_env(),
        "has_api_key": bool(resolved_key),
        "api_key_source": key_source,
        "auto_apply": bool(ar.auto_apply),
        "min_new_turns": ar.min_new_turns,
        "cooldown_sec": ar.cooldown_sec,
        "timeout_sec": ar.timeout_sec,
        "max_messages": ar.max_messages,
    }


def workspace_id(workspace_path: str | Path | None) -> str:
    """Derive a stable, Windows-safe workspace identifier.

    Normalizes the path via os.path.normcase(os.path.abspath(workspace_path))
    and returns '<safe_basename_slug>-<sha256[:10]>'. Returns '' if empty/None.
    """
    if workspace_path is None:
        return ""
    raw = str(workspace_path).strip()
    if not raw:
        return ""

    norm = os.path.normcase(os.path.abspath(raw))
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:10]

    trimmed = norm.rstrip("\\/")
    base = os.path.basename(trimmed)
    if not base:
        base = trimmed.replace(":", "") or "root"

    slug = _SLUG_RE.sub("-", base.lower()).strip("-_")
    if not slug:
        slug = "workspace"
    if len(slug) > 32:
        slug = slug[:32].rstrip("-_") or "workspace"

    return f"{slug}-{digest}"
