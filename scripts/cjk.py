"""CJK + English tokenization and safe SQLite FTS5 query building."""

from __future__ import annotations

import re

# Contiguous CJK (Han ideographs, Kana, Hangul) or ASCII/alphanumeric/underscore runs
_CJK_RANGE = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af"
_SEGMENT_RE = re.compile(rf"([{_CJK_RANGE}]+|[A-Za-z0-9_]+)")
_CJK_ONLY_RE = re.compile(rf"^[{_CJK_RANGE}]+$")
_CAMEL_RE = re.compile(
    r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+"
)
_ASCII_PART_RE = re.compile(r"[A-Za-z0-9]+")

MAX_QUERY_CLAUSES = 24
MAX_BIGRAMS_PER_RUN = 24


def _expand_cjk_run(run: str) -> list[str]:
    """Expand a contiguous CJK run into overlapping bigrams + unigrams."""
    tokens: list[str] = []
    n = len(run)
    if n >= 2:
        for i in range(n - 1):
            tokens.append(run[i : i + 2])
    for ch in run:
        tokens.append(ch)
    return tokens


def _expand_ascii_token(token: str) -> list[str]:
    """Preserve full identifier token and emit helpful sub-parts (snake/camel)."""
    parts: list[str] = [token]
    seen = {token.lower()}

    for sub in token.split("_"):
        if not sub:
            continue
        low = sub.lower()
        if low not in seen:
            parts.append(sub)
            seen.add(low)
        for camel in _CAMEL_RE.findall(sub):
            clow = camel.lower()
            if clow not in seen:
                parts.append(camel)
                seen.add(clow)
    return parts


def tokenize_for_fts(text: str) -> str:
    """Tokenize mixed CJK + English/code text for SQLite FTS5 unicode61.

    - Preserves English, numeric, and code identifiers (including snake_case and
      CamelCase parts so both 'ChannelGateway' and 'Gateway' match).
    - Segments contiguous CJK runs into overlapping bigrams + unigrams so both
      multi-character Chinese phrases and single characters match accurately.
    """
    if not text:
        return ""

    out: list[str] = []
    for match in _SEGMENT_RE.finditer(str(text)):
        seg = match.group(1)
        if _CJK_ONLY_RE.match(seg):
            out.extend(_expand_cjk_run(seg))
        else:
            out.extend(_expand_ascii_token(seg))
    return " ".join(out)


def _fts_quote(term: str) -> str:
    """Safely double-quote a single FTS5 literal token."""
    escaped = term.replace('"', '""')
    return f'"{escaped}"'


def build_fts_query(query: str) -> str:
    """Safely sanitize an arbitrary user query into an FTS5 MATCH expression.

    Never emits unquoted FTS5 operators or raw punctuation, guaranteeing SQLite
    FTS5 MATCH will never raise OperationalError on arbitrary user input.
    Returns '' when the query contains no searchable terms.
    """
    if not query or not isinstance(query, str):
        return ""

    clauses: list[str] = []
    seen_clauses: set[str] = set()

    for match in _SEGMENT_RE.finditer(query):
        if len(clauses) >= MAX_QUERY_CLAUSES:
            break
        seg = match.group(1)

        if _CJK_ONLY_RE.match(seg):
            n = len(seg)
            if n == 1:
                clause = _fts_quote(seg)
            elif n == 2:
                clause = _fts_quote(seg)
            else:
                bigrams: list[str] = []
                seen_bg: set[str] = set()
                for i in range(n - 1):
                    bg = seg[i : i + 2]
                    if bg not in seen_bg:
                        seen_bg.add(bg)
                        bigrams.append(_fts_quote(bg))
                    if len(bigrams) >= MAX_BIGRAMS_PER_RUN:
                        break
                clause = (
                    bigrams[0]
                    if len(bigrams) == 1
                    else "(" + " OR ".join(bigrams) + ")"
                )
            if clause not in seen_clauses:
                seen_clauses.add(clause)
                clauses.append(clause)
        else:
            # Split on underscores into clean alphanumeric FTS5 literal terms so
            # unicode61 matches both 'session_search' and 'session search'.
            sub_tokens = _ASCII_PART_RE.findall(seg)
            for tok in sub_tokens:
                if len(clauses) >= MAX_QUERY_CLAUSES:
                    break
                key = tok.lower()
                if key not in seen_clauses:
                    seen_clauses.add(key)
                    clauses.append(_fts_quote(tok))

    if not clauses:
        return ""
    return " AND ".join(clauses)


def extract_highlight_terms(query: str) -> list[str]:
    """Extract clean search terms from a query for contextual snippet centering."""
    if not query:
        return []
    terms: list[str] = []
    for match in _SEGMENT_RE.finditer(query):
        seg = match.group(1)
        if _CJK_ONLY_RE.match(seg):
            terms.append(seg)
            if len(seg) >= 2:
                for i in range(len(seg) - 1):
                    terms.append(seg[i : i + 2])
        else:
            terms.append(seg)
            for sub in _ASCII_PART_RE.findall(seg):
                if sub != seg:
                    terms.append(sub)
    seen: set[str] = set()
    uniq: list[str] = []
    for t in terms:
        k = t.lower()
        if k and k not in seen:
            seen.add(k)
            uniq.append(t)
    return uniq
