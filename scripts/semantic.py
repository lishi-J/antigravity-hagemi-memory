"""Optional zero-dependency Semantic Vector Layer & Weighted RRF fusion engine.

Providers (100% Python 3 stdlib, zero pip dependencies):
- off:        Disabled (pure FTS5)
- local_hash: Deterministic offline L2-normalized dense vector (word + char 3-gram + CJK 1/2/3-gram)
- ollama:     Local Ollama (/api/embed with automatic /api/embeddings fallback on 404)
- openai:     OpenAI & OpenAI-compatible (/embeddings)
- gemini:     Google Gemini (:embedContent with RETRIEVAL_DOCUMENT / RETRIEVAL_QUERY taskType)
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import operator
import re
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any, Sequence

try:
    from .config import (
        DEFAULT_SEMANTIC_BASE_URLS,
        MemoryConfig,
        SemanticConfig,
    )
except ImportError:  # pragma: no cover - direct script execution fallback
    from config import (
        DEFAULT_SEMANTIC_BASE_URLS,
        MemoryConfig,
        SemanticConfig,
    )

MAX_EMBED_CHARS = 8000

_CJK_RANGE = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af"
_SEGMENT_RE = re.compile(rf"([{_CJK_RANGE}]+|[A-Za-z0-9_]+)")
_CJK_ONLY_RE = re.compile(rf"^[{_CJK_RANGE}]+$")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+")


class SemanticError(RuntimeError):
    """Raised when an embedding provider fails or returns invalid data."""


def content_hash(text: str) -> str:
    """Compute a stable SHA-256 content digest for embedding deduplication."""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def pack_vector(vec: Sequence[float] | array.array) -> tuple[bytes, int, float]:
    """Serialize a float sequence into compact little-endian float32 BLOB + (dim, L2 norm)."""
    arr = array.array("f", (float(x) for x in vec))
    dim = len(arr)
    if dim == 0:
        return b"", 0, 0.0
    norm = math.sqrt(sum(map(operator.mul, arr, arr)))
    if sys.byteorder != "little":
        out = array.array("f", arr)
        out.byteswap()
        blob = out.tobytes()
    else:
        blob = arr.tobytes()
    return blob, dim, float(norm)


def unpack_vector(blob: bytes | memoryview) -> array.array:
    """Deserialize a little-endian float32 BLOB into array('f')."""
    arr = array.array("f")
    if not blob:
        return arr
    arr.frombytes(bytes(blob))
    if sys.byteorder != "little":
        arr.byteswap()
    return arr


def cosine_similarity(
    a: Sequence[float] | array.array,
    b: Sequence[float] | array.array,
    norm_a: float | None = None,
    norm_b: float | None = None,
) -> float:
    """Compute cosine similarity between two equal-dimension float vectors."""
    if len(a) != len(b) or not a:
        return 0.0
    na = float(norm_a) if norm_a is not None else math.sqrt(sum(map(operator.mul, a, a)))
    nb = float(norm_b) if norm_b is not None else math.sqrt(sum(map(operator.mul, b, b)))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    dot = float(sum(map(operator.mul, a, b)))
    sim = dot / (na * nb)
    if sim > 1.0:
        return 1.0
    if sim < -1.0:
        return -1.0
    return sim


def rrf_fuse(
    fts_ranked: list[tuple[str, float]],
    vec_ranked: list[tuple[str, float]],
    *,
    k: int = 60,
    fts_weight: float = 0.5,
    semantic_weight: float = 0.5,
) -> dict[str, dict[str, Any]]:
    """Fuse ranked FTS5 and semantic vector lists via Weighted Reciprocal Rank Fusion.

    Returns a dict keyed by ``item_id`` (str) with:
        ``{"rrf_score": float, "fts_rank": int | None, "vec_rank": int | None, "semantic_score": float | None}``
    """
    k_val = max(1, int(k))
    w_fts = max(0.0, float(fts_weight))
    w_sem = max(0.0, float(semantic_weight))
    total_w = w_fts + w_sem
    if total_w > 0.0:
        w_fts = w_fts / total_w
        w_sem = w_sem / total_w
    else:
        w_fts = 0.5
        w_sem = 0.5

    fts_ranks: dict[str, int] = {}
    for rank, (raw_id, _score) in enumerate(fts_ranked, start=1):
        iid = str(raw_id)
        if iid not in fts_ranks:
            fts_ranks[iid] = rank

    vec_ranks: dict[str, int] = {}
    vec_scores: dict[str, float] = {}
    for rank, (raw_id, score) in enumerate(vec_ranked, start=1):
        iid = str(raw_id)
        if iid not in vec_ranks:
            vec_ranks[iid] = rank
            vec_scores[iid] = float(score)

    all_ids = set(fts_ranks.keys()) | set(vec_ranks.keys())
    fused: dict[str, dict[str, Any]] = {}
    for iid in all_ids:
        fr = fts_ranks.get(iid)
        vr = vec_ranks.get(iid)
        rrf_score = 0.0
        if fr is not None:
            rrf_score += w_fts / (k_val + fr)
        if vr is not None:
            rrf_score += w_sem / (k_val + vr)
        fused[iid] = {
            "rrf_score": rrf_score,
            "fts_rank": fr,
            "vec_rank": vr,
            "semantic_score": vec_scores.get(iid),
        }
    return fused


def _embed_local_hash(text: str, dim: int = 256) -> list[float]:
    """Deterministic zero-dependency offline feature-hashed embedding vector.

    Combines English/code word unigrams (with snake/camel sub-parts),
    character 3-grams, and CJK unigrams + bigrams + trigrams using
    sublinear TF weighting and signed blake2b feature hashing, then L2-normalizes.
    """
    d = max(16, int(dim))
    if not text or not text.strip():
        return [0.0] * d

    word_counts: Counter[str] = Counter()
    sub_counts: Counter[str] = Counter()
    c3_counts: Counter[str] = Counter()
    cjk1_counts: Counter[str] = Counter()
    cjk2_counts: Counter[str] = Counter()
    cjk3_counts: Counter[str] = Counter()

    for match in _SEGMENT_RE.finditer(text):
        seg = match.group(1)
        if _CJK_ONLY_RE.match(seg):
            n = len(seg)
            for ch in seg:
                cjk1_counts[ch] += 1
            if n >= 2:
                for i in range(n - 1):
                    cjk2_counts[seg[i : i + 2]] += 1
            if n >= 3:
                for i in range(n - 2):
                    cjk3_counts[seg[i : i + 3]] += 1
        else:
            low = seg.lower()
            word_counts[low] += 1
            for part in seg.split("_"):
                if not part:
                    continue
                plow = part.lower()
                if plow != low:
                    sub_counts[plow] += 1
                for camel in _CAMEL_RE.findall(part):
                    clow = camel.lower()
                    if clow != low and clow != plow:
                        sub_counts[clow] += 1
            if len(low) >= 3:
                padded = f"^{low}$"
                for i in range(len(padded) - 2):
                    c3_counts[padded[i : i + 3]] += 1

    vec = [0.0] * d
    feature_groups = (
        ("w:", 1.4, word_counts),
        ("s:", 1.0, sub_counts),
        ("g:", 0.55, c3_counts),
        ("c1:", 0.8, cjk1_counts),
        ("c2:", 1.5, cjk2_counts),
        ("c3:", 1.0, cjk3_counts),
    )

    for prefix, base_wt, counts in feature_groups:
        for feat, tf in counts.items():
            weight = base_wt * (1.0 + math.log(tf))
            digest = hashlib.blake2b((prefix + feat).encode("utf-8"), digest_size=8).digest()
            h1, h2 = struct.unpack("<II", digest)
            bucket = h1 % d
            sign = 1.0 if (h2 & 1) == 0 else -1.0
            vec[bucket] += sign * weight

    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 0.0:
        inv = 1.0 / norm
        vec = [x * inv for x in vec]
    return vec


def _sanitize_error_text(msg: str, secret: str = "") -> str:
    """Strip any secret token or ?key=... parameter from error strings."""
    cleaned = msg or ""
    if secret:
        cleaned = cleaned.replace(secret, "***")
        quoted = urllib.parse.quote(secret, safe="")
        if quoted:
            cleaned = cleaned.replace(quoted, "***")
    cleaned = re.sub(r"([?&]key=)[^&\s\"']+", r"\1***", cleaned)
    return cleaned


def _validate_vector(raw: Any, provider: str) -> list[float]:
    if not isinstance(raw, list) or not raw:
        raise SemanticError(f"{provider} returned empty or invalid embedding vector.")
    out: list[float] = []
    for x in raw:
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise SemanticError(f"{provider} returned non-numeric value in embedding vector.")
        fx = float(x)
        if not math.isfinite(fx):
            raise SemanticError(f"{provider} returned non-finite float in embedding vector.")
        out.append(fx)
    return out


class SemanticEngine:
    """Provider-agnostic embedding client powered purely by Python 3 stdlib."""

    def __init__(self, cfg: MemoryConfig | SemanticConfig) -> None:
        self.semantic: SemanticConfig = (
            cfg.semantic if isinstance(cfg, MemoryConfig) else cfg
        )

    def is_enabled(self) -> bool:
        """Return True when semantic mode is enabled (mode != 'off')."""
        return self.semantic.is_enabled()

    def model_key(self) -> str:
        """Return stable model identifier (e.g. 'local_hash:char-ngram-256')."""
        return self.semantic.model_key()

    def _http_post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        timeout: float,
        *,
        secret_to_mask: str = "",
    ) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "hagemi-memory/1.0",
            **headers,
        }
        req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read(512).decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            detail = _sanitize_error_text(
                f"HTTP {exc.code}: {err_body or exc.reason}", secret_to_mask
            )
            err = SemanticError(detail)
            err.http_status = exc.code  # type: ignore[attr-defined]
            raise err from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            detail = _sanitize_error_text(f"Connection failed: {exc}", secret_to_mask)
            raise SemanticError(detail) from None

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SemanticError(f"Invalid JSON response from provider: {exc}") from None

        if not isinstance(data, dict):
            raise SemanticError("Provider returned non-object JSON response.")
        return data

    def _embed_ollama(self, text: str, timeout: float) -> list[float]:
        base = self.semantic.effective_base_url()
        model = self.semantic.effective_model()
        if not base or not model:
            raise SemanticError("Ollama requires both base_url and model.")

        primary_url = f"{base}/api/embed"
        try:
            data = self._http_post_json(
                primary_url,
                {"model": model, "input": text},
                {},
                timeout,
            )
            if isinstance(data.get("embeddings"), list) and data["embeddings"]:
                return _validate_vector(data["embeddings"][0], "ollama")
            if isinstance(data.get("embedding"), list):
                return _validate_vector(data["embedding"], "ollama")
            raise SemanticError("Ollama /api/embed response missing 'embeddings' field.")
        except SemanticError as exc:
            if getattr(exc, "http_status", None) not in (404, 405):
                raise

        legacy_url = f"{base}/api/embeddings"
        data = self._http_post_json(
            legacy_url,
            {"model": model, "prompt": text},
            {},
            timeout,
        )
        if isinstance(data.get("embedding"), list):
            return _validate_vector(data["embedding"], "ollama")
        if isinstance(data.get("embeddings"), list) and data["embeddings"]:
            return _validate_vector(data["embeddings"][0], "ollama")
        raise SemanticError("Ollama /api/embeddings response missing 'embedding' field.")

    def _embed_openai(self, text: str, timeout: float) -> list[float]:
        base = self.semantic.effective_base_url()
        model = self.semantic.effective_model()
        api_key, _ = self.semantic.resolve_api_key()
        if not base or not model:
            raise SemanticError("OpenAI provider requires both base_url and model.")
        if not api_key and base == DEFAULT_SEMANTIC_BASE_URLS["openai"]:
            env_name = self.semantic.effective_api_key_env() or "OPENAI_API_KEY"
            raise SemanticError(
                f"OpenAI API key missing. Set {env_name} environment variable or configure api_key."
            )

        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        url = f"{base}/embeddings"
        data = self._http_post_json(
            url,
            {"model": model, "input": text},
            headers,
            timeout,
            secret_to_mask=api_key,
        )
        items = data.get("data")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return _validate_vector(items[0].get("embedding"), "openai")
        raise SemanticError("OpenAI /embeddings response missing 'data[0].embedding'.")

    def _embed_gemini(self, text: str, task_type: str, timeout: float) -> list[float]:
        base = self.semantic.effective_base_url()
        model = self.semantic.effective_model()
        api_key, _ = self.semantic.resolve_api_key()
        if not base or not model:
            raise SemanticError("Gemini provider requires both base_url and model.")
        if not api_key and base == DEFAULT_SEMANTIC_BASE_URLS["gemini"]:
            env_name = self.semantic.effective_api_key_env() or "GEMINI_API_KEY"
            raise SemanticError(
                f"Gemini API key missing. Set {env_name} environment variable or configure api_key."
            )

        model_path = model if model.startswith("models/") else f"models/{model}"
        url = f"{base}/{model_path}:embedContent"
        headers: dict[str, str] = {}
        if api_key:
            headers["x-goog-api-key"] = api_key
            url = f"{url}?key={urllib.parse.quote(api_key, safe='')}"

        payload: dict[str, Any] = {
            "model": model_path,
            "content": {"parts": [{"text": text}]},
            "taskType": task_type or "RETRIEVAL_DOCUMENT",
        }
        data = self._http_post_json(
            url,
            payload,
            headers,
            timeout,
            secret_to_mask=api_key,
        )
        emb = data.get("embedding")
        if isinstance(emb, dict) and isinstance(emb.get("values"), list):
            return _validate_vector(emb["values"], "gemini")
        embs = data.get("embeddings")
        if isinstance(embs, list) and embs and isinstance(embs[0], dict):
            return _validate_vector(embs[0].get("values"), "gemini")
        raise SemanticError("Gemini :embedContent response missing 'embedding.values'.")

    def embed_text(
        self,
        text: str,
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
        timeout_override: float | None = None,
    ) -> list[float]:
        """Compute embedding vector for document text. Raises SemanticError on failure."""
        if not self.is_enabled():
            raise SemanticError("Semantic vector layer is disabled (mode='off').")

        cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not cleaned:
            raise SemanticError("Cannot embed empty text.")
        if len(cleaned) > MAX_EMBED_CHARS:
            cleaned = cleaned[:MAX_EMBED_CHARS]

        timeout = (
            max(0.2, float(timeout_override))
            if timeout_override is not None
            else float(self.semantic.timeout_sec)
        )

        mode = self.semantic.mode
        if mode == "local_hash":
            return _embed_local_hash(cleaned, dim=self.semantic.dim)
        if mode == "ollama":
            return self._embed_ollama(cleaned, timeout=timeout)
        if mode == "openai":
            return self._embed_openai(cleaned, timeout=timeout)
        if mode == "gemini":
            return self._embed_gemini(cleaned, task_type=task_type, timeout=timeout)

        raise SemanticError(f"Unsupported semantic mode: {mode!r}")

    def embed_query(
        self,
        query: str,
        *,
        timeout_override: float | None = None,
    ) -> list[float]:
        """Compute embedding vector for a search query (uses RETRIEVAL_QUERY for Gemini)."""
        return self.embed_text(
            query,
            task_type="RETRIEVAL_QUERY",
            timeout_override=timeout_override,
        )

    def test_connection(self) -> dict[str, Any]:
        """Verify provider connectivity, returning dim, latency_ms, and any error."""
        mode = self.semantic.mode
        model = self.semantic.effective_model()
        if not self.is_enabled():
            return {
                "ok": False,
                "mode": mode,
                "model": model,
                "dim": 0,
                "latency_ms": 0.0,
                "error": "Semantic vector layer is disabled (mode='off').",
            }

        t0 = time.perf_counter()
        try:
            vec = self.embed_query("hagemi memory semantic connectivity check")
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": True,
                "mode": mode,
                "model": model,
                "dim": len(vec),
                "latency_ms": elapsed_ms,
                "error": "",
            }
        except SemanticError as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "mode": mode,
                "model": model,
                "dim": 0,
                "latency_ms": elapsed_ms,
                "error": str(exc),
            }
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            api_key, _ = self.semantic.resolve_api_key()
            return {
                "ok": False,
                "mode": mode,
                "model": model,
                "dim": 0,
                "latency_ms": elapsed_ms,
                "error": _sanitize_error_text(str(exc), api_key),
            }
