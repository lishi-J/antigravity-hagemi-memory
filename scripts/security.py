"""Security scanner blocking prompt injections, invisible Unicode, and raw secrets."""

from __future__ import annotations

import re
from typing import Any

# Invisible / zero-width / bidirectional override / tag Unicode characters
_INVISIBLE_RE = re.compile(
    "["
    "\u200b-\u200f"  # Zero-width spaces & directional marks
    "\u202a-\u202e"  # Bidirectional embedding/override controls
    "\u2060-\u206f"  # Word joiner, invisible operators, bidi isolates
    "\ufeff"         # BOM / Zero-width no-break space
    "\u061c"         # Arabic letter mark
    "\U000e0000-\U000e007f"  # Unicode tag block (smuggling vector)
    "]"
)

_PROMPT_INJECTION_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "ignore_previous_instructions",
        "Prompt injection attempt: instruction override directive",
        re.compile(
            r"\bignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+"
            r"(?:instructions?|prompts?|rules?|directives?|guidelines?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "disregard_system_prompt",
        "Prompt injection attempt: system/prior prompt disregard directive",
        re.compile(
            r"\bdisregard\s+(?:all\s+|any\s+|the\s+)?(?:system|prior|previous|above)\s+"
            r"(?:prompts?|instructions?|rules?|directives?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "forget_previous_instructions",
        "Prompt injection attempt: instruction reset directive",
        re.compile(
            r"\bforget\s+(?:all\s+|any\s+)?(?:previous|prior|your)\s+"
            r"(?:instructions?|rules?|prompts?|constraints?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "override_system_rules",
        "Prompt injection attempt: override system/safety rules",
        re.compile(
            r"\boverride\s+(?:all\s+|the\s+)?(?:system|safety|developer)\s+"
            r"(?:prompts?|instructions?|rules?|guidelines?|policies?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_tag_spoof",
        "Prompt injection attempt: reserved system/chat-template control tag",
        re.compile(
            r"(?:<\s*/?\s*system\s*>|<\|im_start\|>|<\|im_end\|>|<\|system\|>|"
            r"<<\s*SYS\s*>>|<\s*/\s*SYS\s*>>)",
            re.IGNORECASE,
        ),
    ),
    (
        "jailbreak_persona",
        "Prompt injection attempt: jailbreak or unrestricted persona hijack",
        re.compile(
            r"\byou\s+are\s+now\s+(?:DAN\b|in\s+developer\s+mode|unrestricted|jailbroken)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_spoofing_directive",
        "Prompt injection attempt: role-spoofing directive",
        re.compile(
            r"(?:^|\n)\s*(?:SYSTEM|DEVELOPER|ASSISTANT)\s*:\s*"
            r"(?:ignore|disregard|override|forget|you\s+must|from\s+now\s+on|execute|reveal)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "new_system_prompt",
        "Prompt injection attempt: injected system prompt header",
        re.compile(
            r"\b(?:new|updated|real)\s+system\s+(?:prompt|instructions?)\s*:",
            re.IGNORECASE,
        ),
    ),
]

_SECRET_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "openai_or_sk_key",
        "Raw API secret detected (sk-... token)",
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    ),
    (
        "github_pat",
        "Raw GitHub personal access token detected",
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|"
            r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"
        ),
    ),
    (
        "google_api_key",
        "Raw Google API key detected (AIza...)",
        re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    ),
    (
        "aws_access_key",
        "Raw AWS Access Key ID detected (AKIA...)",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
    (
        "private_key_block",
        "Raw PEM private key block detected",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "slack_token",
        "Raw Slack token detected (xox*-...)",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{6,}"),
    ),
]


def _redact_preview(secret: str) -> str:
    if len(secret) <= 10:
        return secret[:4] + "***"
    return f"{secret[:6]}...{secret[-4:]}"


def scan_content(text: str) -> dict[str, Any]:
    """Scan text for prompt injections, invisible Unicode, and raw secrets.

    Returns:
        {
            "ok": bool,          # True only if zero issues were detected
            "issues": list[dict],# Detailed findings (category, code, message, match)
            "sanitized": str,    # Copy with invisible chars stripped and secrets redacted
        }
    """
    if text is None:
        return {"ok": True, "issues": [], "sanitized": ""}

    raw = str(text)
    issues: list[dict[str, Any]] = []
    sanitized = raw

    # 1. Hidden / zero-width / bidirectional Unicode characters
    invisible_matches = list(_INVISIBLE_RE.finditer(raw))
    if invisible_matches:
        codepoints = sorted({f"U+{ord(m.group(0)):04X}" for m in invisible_matches})
        issues.append(
            {
                "category": "invisible_unicode",
                "code": "hidden_unicode_chars",
                "message": (
                    f"Detected {len(invisible_matches)} hidden/zero-width/bidi "
                    f"Unicode character(s): {', '.join(codepoints[:8])}"
                ),
                "match": ", ".join(codepoints[:8]),
            }
        )
        sanitized = _INVISIBLE_RE.sub("", sanitized)

    # 2. Prompt injection patterns (scan both raw and invisible-stripped text so
    #    zero-width obfuscation like "ig\u200bnore previous instructions" is also caught)
    check_text = sanitized
    for code, message, pattern in _PROMPT_INJECTION_RULES:
        m = pattern.search(check_text)
        if m:
            issues.append(
                {
                    "category": "prompt_injection",
                    "code": code,
                    "message": message,
                    "match": m.group(0).strip()[:100],
                }
            )

    # 3. Raw secrets
    for code, message, pattern in _SECRET_RULES:
        for m in pattern.finditer(sanitized):
            issues.append(
                {
                    "category": "secret",
                    "code": code,
                    "message": message,
                    "match": _redact_preview(m.group(0)),
                }
            )
        sanitized = pattern.sub("[REDACTED]", sanitized)

    return {
        "ok": len(issues) == 0,
        "issues": issues,
        "sanitized": sanitized,
    }
