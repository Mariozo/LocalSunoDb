"""Deterministic speech-safe text derivation for Contract-v2 responses."""

from __future__ import annotations

import re


_FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://|mailto:)[^)]+\)")
_AUTOLINK = re.compile(r"<(?:https?://|mailto:)[^>]+>")
_BARE_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_MARKDOWN_MARKERS = re.compile(r"(?m)^[ \t]{0,3}(?:#{1,6}\s+|[-+*]\s+|>\s+)")
_INLINE_MARKERS = re.compile(r"[*_~`]+")
_WHITESPACE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?])")


def speech_safe_text(text: str) -> str:
    """Return TTS-suitable natural text without URLs, fenced code or Markdown syntax."""
    value = str(text or "")
    if not value:
        return ""
    value = _FENCED_CODE.sub(" ", value)
    value = _MARKDOWN_LINK.sub(lambda match: match.group(1), value)
    value = _AUTOLINK.sub(" ", value)
    value = _BARE_URL.sub(" ", value)
    value = _MARKDOWN_MARKERS.sub("", value)
    value = _INLINE_MARKERS.sub("", value)
    value = _WHITESPACE.sub(" ", value).strip()
    value = _SPACE_BEFORE_PUNCT.sub(r"\1", value)
    return value
