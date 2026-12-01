"""Deterministic bounded retrieval for Elza Core Memory v1."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .memory import (
    MemoryItem,
    MemoryKind,
    MemorySensitivity,
    MemoryState,
    _parse_iso8601,
    _require_text,
)


@dataclass(frozen=True)
class MemoryQuery:
    text: str
    scopes: tuple[str, ...]
    kinds: tuple[MemoryKind, ...] = ()
    max_items: int = 8
    max_chars: int = 4000
    min_confidence: float = 0.0
    include_sensitive: bool = False

    def __post_init__(self) -> None:
        _require_text("memory query text", self.text)

        scopes = tuple(self.scopes)
        if not scopes:
            raise ValueError("memory query scopes must not be empty")
        for scope in scopes:
            _require_text("memory query scope", scope)
        if len(set(scopes)) != len(scopes):
            raise ValueError("memory query scopes must be unique")

        kinds: tuple[MemoryKind, ...]
        try:
            kinds = tuple(MemoryKind(kind) for kind in self.kinds)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory query kinds contain an invalid kind") from exc
        if len(set(kinds)) != len(kinds):
            raise ValueError("memory query kinds must be unique")

        if isinstance(self.max_items, bool) or not isinstance(self.max_items, int):
            raise ValueError("memory query max_items must be an integer")
        if self.max_items < 0:
            raise ValueError("memory query max_items must be non-negative")
        if isinstance(self.max_chars, bool) or not isinstance(self.max_chars, int):
            raise ValueError("memory query max_chars must be an integer")
        if self.max_chars < 0:
            raise ValueError("memory query max_chars must be non-negative")

        min_confidence = float(self.min_confidence)
        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError("memory query min_confidence must be between 0.0 and 1.0")

        object.__setattr__(self, "scopes", scopes)
        object.__setattr__(self, "kinds", kinds)
        object.__setattr__(self, "min_confidence", min_confidence)
        object.__setattr__(self, "include_sensitive", bool(self.include_sensitive))


@dataclass(frozen=True)
class MemoryRetrievalResult:
    items: tuple[MemoryItem, ...]
    total_chars: int
    eligible_items: int
    omitted_items: int

    def to_metadata(self) -> dict[str, object]:
        return {
            "selected_memory_ids": [item.id for item in self.items],
            "memory_items": len(self.items),
            "memory_chars": self.total_chars,
            "eligible_memory_items": self.eligible_items,
            "omitted_memory_items": self.omitted_items,
        }


def _tokens(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"[^\W_]+", str(text).casefold(), flags=re.UNICODE))


def _item_tokens(item: MemoryItem) -> frozenset[str]:
    parts = [item.content, *item.tags]
    return _tokens(" ".join(parts))


class MemoryRetriever:
    """Select relevant Memory v1 items with deterministic hard budgets."""

    def retrieve(
        self,
        query: MemoryQuery,
        candidates: Iterable[MemoryItem],
    ) -> MemoryRetrievalResult:
        if not isinstance(query, MemoryQuery):
            raise TypeError("memory retrieval requires a MemoryQuery")

        candidate_items = tuple(candidates)
        seen_ids: set[str] = set()
        for item in candidate_items:
            if not isinstance(item, MemoryItem):
                raise TypeError("memory candidates must be MemoryItem instances")
            if item.id in seen_ids:
                raise ValueError(f"Duplicate memory id: {item.id}")
            seen_ids.add(item.id)

        allowed_scopes = set(query.scopes)
        allowed_kinds = set(query.kinds)
        eligible: list[MemoryItem] = []
        for item in candidate_items:
            if item.scope not in allowed_scopes:
                continue
            if item.state is not MemoryState.ACTIVE:
                continue
            if allowed_kinds and item.kind not in allowed_kinds:
                continue
            if item.confidence < query.min_confidence:
                continue
            if (
                item.sensitivity is MemorySensitivity.SENSITIVE
                and not query.include_sensitive
            ):
                continue
            eligible.append(item)

        superseded_ids = {
            item.supersedes_id
            for item in eligible
            if item.supersedes_id is not None
        }
        eligible = [item for item in eligible if item.id not in superseded_ids]
        eligible_count = len(eligible)

        query_tokens = _tokens(query.text)
        scope_position = {scope: index for index, scope in enumerate(query.scopes)}
        ranked: list[tuple[MemoryItem, int]] = []
        for item in eligible:
            overlap = len(query_tokens.intersection(_item_tokens(item)))
            if item.pinned or overlap > 0:
                ranked.append((item, overlap))

        ranked.sort(
            key=lambda candidate: (
                -int(candidate[0].pinned),
                -candidate[1],
                scope_position[candidate[0].scope],
                -candidate[0].confidence,
                -_parse_iso8601("updated_at", candidate[0].updated_at).timestamp(),
                candidate[0].id,
            )
        )

        selected: list[MemoryItem] = []
        total_chars = 0
        for item, _overlap in ranked:
            if len(selected) >= query.max_items:
                break
            item_chars = len(item.content)
            if total_chars + item_chars > query.max_chars:
                continue
            selected.append(item)
            total_chars += item_chars

        return MemoryRetrievalResult(
            items=tuple(selected),
            total_chars=total_chars,
            eligible_items=eligible_count,
            omitted_items=eligible_count - len(selected),
        )
