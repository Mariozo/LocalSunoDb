"""Host-neutral evidence declarations and deterministic evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from .model import SourceRef


@dataclass(frozen=True)
class EvidenceRequirement:
    """Mechanical source requirements declared by a Skill policy."""

    id: str
    min_sources: int = 1
    allowed_source_kinds: tuple[str, ...] = ()
    required_source_metadata: tuple[str, ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        if not str(self.id or "").strip():
            raise ValueError("Evidence requirement id must be a non-empty string")
        if self.min_sources < 1:
            raise ValueError("Evidence min_sources must be at least 1")
        if any(not str(kind or "").strip() for kind in self.allowed_source_kinds):
            raise ValueError("Evidence allowed source kinds must be non-empty strings")
        if any(not str(key or "").strip() for key in self.required_source_metadata):
            raise ValueError("Evidence required metadata keys must be non-empty strings")


@dataclass(frozen=True)
class EvidenceItem:
    """Evidence offered for one declared requirement."""

    requirement_id: str
    sources: tuple[SourceRef, ...] = ()
    claim: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not str(self.requirement_id or "").strip():
            raise ValueError("Evidence item requirement_id must be a non-empty string")


@dataclass(frozen=True)
class EvidenceEvaluation:
    requirement_id: str
    satisfied: bool
    valid_source_count: int
    source_ids: tuple[str, ...] = ()
    rejected_source_ids: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()


class EvidenceEvaluator:
    """Evaluate declared evidence requirements without domain-specific inference."""

    def evaluate(
        self,
        requirement: EvidenceRequirement,
        items: Iterable[EvidenceItem],
    ) -> EvidenceEvaluation:
        seen: set[tuple[str, str]] = set()
        valid_sources: list[SourceRef] = []
        rejected_ids: list[str] = []

        allowed_kinds = set(requirement.allowed_source_kinds)
        required_metadata = tuple(requirement.required_source_metadata)

        for item in items:
            if item.requirement_id != requirement.id:
                continue
            for source in item.sources:
                key = (source.id, source.kind)
                if key in seen:
                    continue
                seen.add(key)

                if allowed_kinds and source.kind not in allowed_kinds:
                    rejected_ids.append(source.id)
                    continue
                if any(metadata_key not in source.metadata for metadata_key in required_metadata):
                    rejected_ids.append(source.id)
                    continue
                valid_sources.append(source)

        satisfied = len(valid_sources) >= requirement.min_sources
        reasons: list[str] = []
        if not satisfied:
            reasons.append(
                f"requirement {requirement.id!r} needs {requirement.min_sources} distinct source(s); "
                f"found {len(valid_sources)}"
            )

        return EvidenceEvaluation(
            requirement_id=requirement.id,
            satisfied=satisfied,
            valid_source_count=len(valid_sources),
            source_ids=tuple(source.id for source in valid_sources),
            rejected_source_ids=tuple(rejected_ids),
            reasons=tuple(reasons),
        )
