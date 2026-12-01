"""Host-neutral Memory v1 extraction candidate contract and validation."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from .contract_v2 import CoreRequestV2
from .errors import CoreError, ErrorCategory
from .memory import MemoryKind, MemorySensitivity
from .memory_write_policy import MemoryMutationOperation, MemoryProposalOrigin


def _require_text(name: str, value: object) -> str:
    text = str(value or "")
    if not text.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return text


def _require_limit(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


@dataclass(frozen=True)
class MemoryExtractionCandidate:
    """Untrusted candidate for a possible durable Memory mutation."""

    operation: MemoryMutationOperation
    scope: str
    origin: MemoryProposalOrigin
    kind: MemoryKind | None = None
    content: str | None = None
    sensitivity: MemorySensitivity = MemorySensitivity.STANDARD
    confidence: float = 1.0
    target_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        try:
            operation = MemoryMutationOperation(self.operation)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory extraction operation is invalid") from exc
        try:
            origin = MemoryProposalOrigin(self.origin)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory extraction origin is invalid") from exc
        try:
            sensitivity = MemorySensitivity(self.sensitivity)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory extraction sensitivity is invalid") from exc

        scope = _require_text("memory scope", self.scope)
        confidence = float(self.confidence)
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("memory confidence must be between 0.0 and 1.0")

        kind = self.kind
        if kind is not None:
            try:
                kind = MemoryKind(kind)
            except (TypeError, ValueError) as exc:
                raise ValueError("memory kind is invalid") from exc

        content = self.content
        target_id = self.target_id
        if operation in {MemoryMutationOperation.CREATE, MemoryMutationOperation.SUPERSEDE}:
            if kind is None:
                raise ValueError("memory kind is required for create/supersede")
            content = _require_text("memory content", content)

        if operation is MemoryMutationOperation.CREATE:
            if target_id is not None:
                raise ValueError("create must not specify target_id")
        elif operation is MemoryMutationOperation.SUPERSEDE:
            target_id = _require_text("target_id", target_id)
        else:
            target_id = _require_text("target_id", target_id)
            if kind is not None or content is not None:
                raise ValueError("delete must not specify replacement kind/content")

        if not isinstance(self.metadata, dict):
            raise TypeError("memory extraction metadata must be a dict")

        object.__setattr__(self, "operation", operation)
        object.__setattr__(self, "scope", scope)
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "content", content)
        object.__setattr__(self, "sensitivity", sensitivity)
        object.__setattr__(self, "confidence", confidence)
        object.__setattr__(self, "target_id", target_id)
        object.__setattr__(self, "metadata", dict(self.metadata))


@dataclass(frozen=True)
class MemoryExtractionRequest:
    """Bounded immutable interaction facts supplied to a Memory extractor."""

    request_id: str
    conversation_id: str
    message_id: str
    language: str
    user_message: str
    final_text: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _require_text("request_id", self.request_id))
        object.__setattr__(self, "conversation_id", _require_text("conversation_id", self.conversation_id))
        object.__setattr__(self, "message_id", _require_text("message_id", self.message_id))
        object.__setattr__(self, "language", str(self.language or ""))
        object.__setattr__(self, "user_message", str(self.user_message or ""))
        object.__setattr__(self, "final_text", str(self.final_text or ""))
        if not isinstance(self.metadata, dict):
            raise TypeError("memory extraction request metadata must be a dict")
        object.__setattr__(self, "metadata", copy.deepcopy(self.metadata))

    @classmethod
    def from_core_request(
        cls,
        request: CoreRequestV2,
        *,
        final_text: str,
    ) -> "MemoryExtractionRequest":
        if not isinstance(request, CoreRequestV2):
            raise TypeError("Memory extraction requires CoreRequestV2")
        extraction_metadata: dict[str, Any] = {}
        if "memory_scopes" in request.metadata:
            extraction_metadata["memory_scopes"] = copy.deepcopy(
                request.metadata["memory_scopes"]
            )
        return cls(
            request_id=request.request_id,
            conversation_id=request.conversation_id,
            message_id=request.message_id,
            language=request.language,
            user_message=request.message,
            final_text=final_text,
            metadata=extraction_metadata,
        )


class MemoryExtractor(Protocol):
    async def extract(
        self,
        request: MemoryExtractionRequest,
    ) -> tuple[MemoryExtractionCandidate, ...]: ...


class ExplicitMemoryIntentVerifier(Protocol):
    def is_explicit(
        self,
        request: CoreRequestV2,
        candidate: MemoryExtractionCandidate,
    ) -> bool: ...


@dataclass(frozen=True)
class MemoryExtractionBatch:
    candidates: tuple[MemoryExtractionCandidate, ...]
    duplicate_candidates: int = 0


def candidate_fingerprint(candidate: MemoryExtractionCandidate) -> str:
    if not isinstance(candidate, MemoryExtractionCandidate):
        raise TypeError("candidate must be a MemoryExtractionCandidate")
    payload = {
        "operation": candidate.operation.value,
        "scope": candidate.scope,
        "origin": candidate.origin.value,
        "kind": None if candidate.kind is None else candidate.kind.value,
        "content": candidate.content,
        "sensitivity": candidate.sensitivity.value,
        "confidence": candidate.confidence,
        "target_id": candidate.target_id,
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _error(code: str, user_message: str, diagnostic: str = "") -> CoreError:
    return CoreError(
        code=code,
        category=ErrorCategory.INTERNAL,
        user_message=user_message,
        retryable=False,
        diagnostic=diagnostic,
    )


def validate_extraction_batch(
    raw: object,
    *,
    allowed_scopes: tuple[str, ...],
    max_candidates: int = 8,
    max_content_chars: int = 2000,
    max_metadata_keys: int = 16,
    max_metadata_bytes: int = 4000,
) -> MemoryExtractionBatch:
    """Validate the complete bounded extractor result before any write occurs."""

    max_candidates = _require_limit("max_candidates", max_candidates)
    max_content_chars = _require_limit("max_content_chars", max_content_chars)
    max_metadata_keys = _require_limit("max_metadata_keys", max_metadata_keys)
    max_metadata_bytes = _require_limit("max_metadata_bytes", max_metadata_bytes)

    if isinstance(allowed_scopes, (str, bytes)):
        raise ValueError("allowed_scopes must be a tuple of strings")
    try:
        scopes = tuple(allowed_scopes)
    except TypeError as exc:
        raise ValueError("allowed_scopes must be iterable") from exc
    if any(not isinstance(scope, str) or not scope.strip() for scope in scopes):
        raise ValueError("allowed_scopes must contain only non-empty strings")
    if len(set(scopes)) != len(scopes):
        raise ValueError("allowed_scopes must be unique")

    if isinstance(raw, (str, bytes)):
        raise _error(
            "memory_extraction_invalid_result",
            "Memory extraction returned invalid data",
            "extractor result must be an iterable of candidates",
        )
    try:
        iterator = iter(raw)  # type: ignore[arg-type]
    except TypeError as exc:
        raise _error(
            "memory_extraction_invalid_result",
            "Memory extraction returned invalid data",
            f"extractor result is not iterable: {type(raw).__name__}",
        ) from exc

    candidate_list: list[object] = []
    for candidate in iterator:
        candidate_list.append(candidate)
        if len(candidate_list) > max_candidates:
            raise _error(
                "memory_extraction_limit_exceeded",
                "Memory extraction exceeded configured limits",
                f"candidate_count>{max_candidates} max_candidates={max_candidates}",
            )
    candidates = tuple(candidate_list)

    for candidate in candidates:
        if not isinstance(candidate, MemoryExtractionCandidate):
            raise _error(
                "memory_extraction_invalid_result",
                "Memory extraction returned invalid data",
                f"invalid candidate type: {type(candidate).__name__}",
            )
        if candidate.scope not in scopes:
            raise _error(
                "memory_extraction_scope_invalid",
                "Memory extraction returned an invalid scope",
                "candidate scope is outside the resolved request scopes",
            )
        if candidate.content is not None and len(candidate.content) > max_content_chars:
            raise _error(
                "memory_extraction_limit_exceeded",
                "Memory extraction exceeded configured limits",
                f"content_chars={len(candidate.content)} max_content_chars={max_content_chars}",
            )
        if len(candidate.metadata) > max_metadata_keys:
            raise _error(
                "memory_extraction_limit_exceeded",
                "Memory extraction exceeded configured limits",
                f"metadata_keys={len(candidate.metadata)} max_metadata_keys={max_metadata_keys}",
            )
        try:
            metadata_bytes = len(
                json.dumps(
                    candidate.metadata,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            )
        except (TypeError, ValueError) as exc:
            raise _error(
                "memory_extraction_invalid_result",
                "Memory extraction returned invalid data",
                "candidate metadata is not JSON serializable",
            ) from exc
        if metadata_bytes > max_metadata_bytes:
            raise _error(
                "memory_extraction_limit_exceeded",
                "Memory extraction exceeded configured limits",
                f"metadata_bytes={metadata_bytes} max_metadata_bytes={max_metadata_bytes}",
            )

    unique: list[MemoryExtractionCandidate] = []
    seen: set[str] = set()
    duplicates = 0
    for candidate in candidates:
        fingerprint = candidate_fingerprint(candidate)
        if fingerprint in seen:
            duplicates += 1
            continue
        seen.add(fingerprint)
        unique.append(candidate)

    return MemoryExtractionBatch(
        candidates=tuple(unique),
        duplicate_candidates=duplicates,
    )


__all__ = [
    "MemoryExtractionBatch",
    "MemoryExtractionCandidate",
    "MemoryExtractionRequest",
    "MemoryExtractor",
    "ExplicitMemoryIntentVerifier",
    "candidate_fingerprint",
    "validate_extraction_batch",
]
