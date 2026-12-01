"""Host-neutral Memory v1 mutation policy and authorization."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from .errors import CoreError, ErrorCategory
from .memory import MemoryItem, MemoryKind, MemorySensitivity, MemorySource, MemoryState


class MemoryMutationOperation(str, Enum):
    CREATE = "create"
    SUPERSEDE = "supersede"
    DELETE = "delete"


class MemoryProposalOrigin(str, Enum):
    USER_EXPLICIT = "user_explicit"
    USER_ASSERTED = "user_asserted"
    HOST_OBSERVED = "host_observed"
    TOOL_OBSERVED = "tool_observed"
    MODEL_INFERRED = "model_inferred"


class MemoryWriteDisposition(str, Enum):
    ALLOW = "ALLOW"
    REQUIRE_CONSENT = "REQUIRE_CONSENT"
    DENY = "DENY"


def _require_text(name: str, value: object) -> str:
    text = str(value or "")
    if not text.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return text


@dataclass(frozen=True)
class MemoryWritePolicySpec:
    automatic_write_min_confidence: float = 0.90

    def __post_init__(self) -> None:
        threshold = float(self.automatic_write_min_confidence)
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("automatic_write_min_confidence must be between 0.0 and 1.0")
        object.__setattr__(self, "automatic_write_min_confidence", threshold)


@dataclass(frozen=True)
class MemoryWriteProposal:
    operation: MemoryMutationOperation
    scope: str
    origin: MemoryProposalOrigin
    source: MemorySource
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
            raise ValueError("memory mutation operation is invalid") from exc
        try:
            origin = MemoryProposalOrigin(self.origin)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory proposal origin is invalid") from exc
        try:
            sensitivity = MemorySensitivity(self.sensitivity)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory sensitivity is invalid") from exc

        scope = _require_text("memory scope", self.scope)
        if not isinstance(self.source, MemorySource):
            raise TypeError("memory source must be a MemorySource")

        confidence = float(self.confidence)
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("memory confidence must be between 0.0 and 1.0")

        kind: MemoryKind | None = self.kind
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
            if content is not None:
                raise ValueError("delete must not specify replacement content")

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
class MemoryWriteDecision:
    disposition: MemoryWriteDisposition
    reason_code: str
    explicit_user_consent: bool
    proposal_fingerprint: str
    target_fingerprint: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "disposition", MemoryWriteDisposition(self.disposition))
        _require_text("reason_code", self.reason_code)
        _require_text("proposal_fingerprint", self.proposal_fingerprint)
        if self.target_fingerprint is not None:
            _require_text("target_fingerprint", self.target_fingerprint)
        object.__setattr__(self, "metadata", dict(self.metadata))


@dataclass(frozen=True)
class MemoryMutationPlan:
    mutation_id: str
    operation: MemoryMutationOperation
    proposal_fingerprint: str
    scope: str
    item: MemoryItem | None
    target_id: str | None
    target_updated_at: str | None
    consent_required: bool
    consented: bool
    reason_code: str


IdFactory = Callable[[], str]


def _source_payload(source: MemorySource) -> dict[str, str]:
    return {
        "kind": source.kind,
        "reference": source.reference,
        "conversation_id": source.conversation_id,
        "message_id": source.message_id,
        "detail": source.detail,
    }


def _proposal_fingerprint(proposal: MemoryWriteProposal) -> str:
    payload = {
        "operation": proposal.operation.value,
        "scope": proposal.scope,
        "origin": proposal.origin.value,
        "source": _source_payload(proposal.source),
        "kind": None if proposal.kind is None else proposal.kind.value,
        "content": proposal.content,
        "sensitivity": proposal.sensitivity.value,
        "confidence": proposal.confidence,
        "target_id": proposal.target_id,
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _target_fingerprint(target: MemoryItem) -> str:
    payload = {
        "id": target.id,
        "scope": target.scope,
        "kind": target.kind.value,
        "content": target.content,
        "created_at": target.created_at,
        "updated_at": target.updated_at,
        "source": _source_payload(target.source),
        "confidence": target.confidence,
        "sensitivity": target.sensitivity.value,
        "state": target.state.value,
        "pinned": target.pinned,
        "tags": list(target.tags),
        "supersedes_id": target.supersedes_id,
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class MemoryWritePolicy:
    """Evaluate and authorize exact Memory v1 mutation intents."""

    def __init__(self, spec: MemoryWritePolicySpec | None = None) -> None:
        self.spec = spec or MemoryWritePolicySpec()
        self._issued_memory_ids: set[str] = set()
        self._issued_mutation_ids: set[str] = set()

    def evaluate(
        self,
        proposal: MemoryWriteProposal,
        *,
        target: MemoryItem | None = None,
    ) -> MemoryWriteDecision:
        if not isinstance(proposal, MemoryWriteProposal):
            raise TypeError("proposal must be a MemoryWriteProposal")

        fingerprint = _proposal_fingerprint(proposal)
        target_fingerprint = None if target is None else _target_fingerprint(target)
        explicit = proposal.origin is MemoryProposalOrigin.USER_EXPLICIT

        if proposal.origin is MemoryProposalOrigin.MODEL_INFERRED:
            return self._decision(
                MemoryWriteDisposition.DENY,
                "model_inferred_denied",
                explicit,
                fingerprint,
                target_fingerprint,
            )

        if proposal.operation is MemoryMutationOperation.DELETE:
            if explicit:
                return self._decision(
                    MemoryWriteDisposition.ALLOW,
                    "explicit_user_delete_allowed",
                    True,
                    fingerprint,
                    target_fingerprint,
                )
            return self._decision(
                MemoryWriteDisposition.DENY,
                "delete_requires_explicit_user",
                False,
                fingerprint,
                target_fingerprint,
            )

        if proposal.sensitivity is MemorySensitivity.SENSITIVE:
            if explicit:
                return self._decision(
                    MemoryWriteDisposition.ALLOW,
                    "explicit_sensitive_memory_allowed",
                    True,
                    fingerprint,
                    target_fingerprint,
                )
            return self._decision(
                MemoryWriteDisposition.DENY,
                "sensitive_requires_explicit_user",
                False,
                fingerprint,
                target_fingerprint,
            )

        if explicit:
            return self._decision(
                MemoryWriteDisposition.ALLOW,
                "explicit_user_allowed",
                True,
                fingerprint,
                target_fingerprint,
            )

        if proposal.kind in {MemoryKind.USER_FACT, MemoryKind.RELATIONSHIP_CONTEXT}:
            return self._decision(
                MemoryWriteDisposition.REQUIRE_CONSENT,
                "personal_context_requires_consent",
                False,
                fingerprint,
                target_fingerprint,
            )

        user_controlled = {
            MemoryKind.PREFERENCE,
            MemoryKind.INSTRUCTION,
            MemoryKind.DECISION,
        }
        if proposal.origin is MemoryProposalOrigin.TOOL_OBSERVED and proposal.kind in user_controlled:
            return self._decision(
                MemoryWriteDisposition.REQUIRE_CONSENT,
                "tool_observed_user_controlled_requires_consent",
                False,
                fingerprint,
                target_fingerprint,
            )

        threshold = self.spec.automatic_write_min_confidence
        trusted_high_confidence = False
        if proposal.origin is MemoryProposalOrigin.USER_ASSERTED:
            trusted_high_confidence = proposal.kind in {
                MemoryKind.PREFERENCE,
                MemoryKind.INSTRUCTION,
                MemoryKind.DECISION,
                MemoryKind.PROJECT_FACT,
                MemoryKind.ENVIRONMENT_FACT,
            }
        elif proposal.origin in {
            MemoryProposalOrigin.HOST_OBSERVED,
            MemoryProposalOrigin.TOOL_OBSERVED,
        }:
            trusted_high_confidence = proposal.kind in {
                MemoryKind.PROJECT_FACT,
                MemoryKind.ENVIRONMENT_FACT,
            }

        if trusted_high_confidence and proposal.confidence >= threshold:
            return self._decision(
                MemoryWriteDisposition.ALLOW,
                "trusted_high_confidence_allowed",
                False,
                fingerprint,
                target_fingerprint,
            )

        return self._decision(
            MemoryWriteDisposition.REQUIRE_CONSENT,
            "consent_required",
            False,
            fingerprint,
            target_fingerprint,
        )

    def authorize(
        self,
        proposal: MemoryWriteProposal,
        decision: MemoryWriteDecision,
        *,
        user_consented: bool = False,
        target: MemoryItem | None = None,
        memory_id_factory: IdFactory,
        mutation_id_factory: IdFactory,
        now: str,
    ) -> MemoryMutationPlan:
        if not isinstance(proposal, MemoryWriteProposal):
            raise TypeError("proposal must be a MemoryWriteProposal")
        if not isinstance(decision, MemoryWriteDecision):
            raise TypeError("decision must be a MemoryWriteDecision")

        fingerprint = _proposal_fingerprint(proposal)
        if fingerprint != decision.proposal_fingerprint:
            raise self._error(
                "memory_write_decision_mismatch",
                "Memory write decision no longer matches the proposal",
            )

        validated_target = self._validate_target(proposal, target)
        if (
            proposal.operation in {MemoryMutationOperation.SUPERSEDE, MemoryMutationOperation.DELETE}
            and decision.target_fingerprint is None
        ):
            raise self._error(
                "memory_write_decision_mismatch",
                "Memory write decision was not bound to the target",
            )
        if decision.target_fingerprint is not None:
            if validated_target is None or _target_fingerprint(validated_target) != decision.target_fingerprint:
                raise self._error(
                    "memory_write_decision_mismatch",
                    "Memory write decision no longer matches the target",
                )

        if decision.disposition is MemoryWriteDisposition.DENY:
            raise self._error(
                "memory_write_denied",
                "Memory write is denied by policy",
            )
        consent_required = decision.disposition is MemoryWriteDisposition.REQUIRE_CONSENT
        if consent_required and not user_consented:
            raise self._error(
                "memory_write_consent_required",
                "Memory write requires explicit user consent",
            )

        memory_id: str | None = None
        if proposal.operation in {MemoryMutationOperation.CREATE, MemoryMutationOperation.SUPERSEDE}:
            memory_id = self._new_memory_id(memory_id_factory)
        mutation_id = self._new_mutation_id(mutation_id_factory)

        item: MemoryItem | None = None
        if memory_id is not None:
            source = MemorySource(
                kind=proposal.source.kind,
                reference=proposal.source.reference,
                conversation_id=proposal.source.conversation_id,
                message_id=proposal.source.message_id,
                detail=proposal.source.detail,
            )
            item = MemoryItem(
                id=memory_id,
                scope=proposal.scope,
                kind=proposal.kind,
                content=proposal.content,
                created_at=now,
                updated_at=now,
                source=source,
                confidence=proposal.confidence,
                sensitivity=proposal.sensitivity,
                state=MemoryState.ACTIVE,
                supersedes_id=(
                    proposal.target_id
                    if proposal.operation is MemoryMutationOperation.SUPERSEDE
                    else None
                ),
            )

        self._issued_mutation_ids.add(mutation_id)
        if memory_id is not None:
            self._issued_memory_ids.add(memory_id)

        return MemoryMutationPlan(
            mutation_id=mutation_id,
            operation=proposal.operation,
            proposal_fingerprint=fingerprint,
            scope=proposal.scope,
            item=item,
            target_id=(None if validated_target is None else validated_target.id),
            target_updated_at=(None if validated_target is None else validated_target.updated_at),
            consent_required=consent_required,
            consented=bool(user_consented or decision.explicit_user_consent),
            reason_code=decision.reason_code,
        )

    @staticmethod
    def _decision(
        disposition: MemoryWriteDisposition,
        reason_code: str,
        explicit_user_consent: bool,
        proposal_fingerprint: str,
        target_fingerprint: str | None,
    ) -> MemoryWriteDecision:
        return MemoryWriteDecision(
            disposition=disposition,
            reason_code=reason_code,
            explicit_user_consent=explicit_user_consent,
            proposal_fingerprint=proposal_fingerprint,
            target_fingerprint=target_fingerprint,
        )

    def _validate_target(
        self,
        proposal: MemoryWriteProposal,
        target: MemoryItem | None,
    ) -> MemoryItem | None:
        if proposal.operation is MemoryMutationOperation.CREATE:
            return None
        if target is None:
            raise self._error(
                "memory_write_target_required",
                "Memory mutation requires an exact target",
            )
        if not isinstance(target, MemoryItem):
            raise self._error(
                "memory_write_target_mismatch",
                "Memory mutation target is invalid",
            )
        if target.id != proposal.target_id:
            raise self._error(
                "memory_write_target_mismatch",
                "Memory mutation target does not match",
            )
        if target.scope != proposal.scope:
            raise self._error(
                "memory_write_cross_scope_target",
                "Memory mutation target belongs to another scope",
            )
        if target.state is not MemoryState.ACTIVE:
            raise self._error(
                "memory_write_target_not_active",
                "Memory mutation target is not active",
            )
        return target

    def _new_memory_id(self, factory: IdFactory) -> str:
        memory_id = str(factory() or "")
        if not memory_id or memory_id in self._issued_memory_ids:
            raise self._error(
                "memory_write_id_collision",
                "Could not allocate a unique memory id",
                category=ErrorCategory.INTERNAL,
            )
        return memory_id

    def _new_mutation_id(self, factory: IdFactory) -> str:
        mutation_id = str(factory() or "")
        if not mutation_id or mutation_id in self._issued_mutation_ids:
            raise self._error(
                "memory_write_mutation_id_collision",
                "Could not allocate a unique memory mutation id",
                category=ErrorCategory.INTERNAL,
            )
        return mutation_id

    @staticmethod
    def _error(
        code: str,
        message: str,
        *,
        category: ErrorCategory = ErrorCategory.INVALID_REQUEST,
    ) -> CoreError:
        return CoreError(
            code=code,
            category=category,
            user_message=message,
            retryable=False,
        )


__all__ = [
    "MemoryMutationOperation",
    "MemoryProposalOrigin",
    "MemoryWriteDisposition",
    "MemoryWritePolicySpec",
    "MemoryWriteProposal",
    "MemoryWriteDecision",
    "MemoryMutationPlan",
    "MemoryWritePolicy",
]
