"""Contract-v2 orchestration for safe Memory v1 extraction and persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from uuid import uuid4

from .contract_v2 import CoreRequestV2
from .errors import CoreError
from .memory import MemoryItem, MemorySensitivity, MemorySource, MemoryState
from .memory_context_v2 import MemoryScopeResolver, MetadataMemoryScopeResolver
from .memory_extraction import (
    ExplicitMemoryIntentVerifier,
    MemoryExtractionCandidate,
    MemoryExtractionRequest,
    MemoryExtractor,
    candidate_fingerprint,
    validate_extraction_batch,
)
from .memory_store import WritableMemoryStore
from .memory_write_policy import (
    MemoryMutationOperation,
    MemoryProposalOrigin,
    MemoryWriteDisposition,
    MemoryWritePolicy,
    MemoryWriteProposal,
)


IdFactory = Callable[[], str]
Clock = Callable[[], str]


def _uuid() -> str:
    return str(uuid4())


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _limit(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _base_metadata(scopes: tuple[str, ...] = (), *, status: str = "ok") -> dict[str, object]:
    return {
        "status": status,
        "requested_scopes": list(scopes),
        "extracted": 0,
        "duplicate_candidates": 0,
        "applied": 0,
        "denied": 0,
        "pending_consent": 0,
        "failed": 0,
        "omitted_by_mutation_budget": 0,
        "decisions": [],
        "pending": [],
    }


@dataclass(frozen=True)
class V2MemoryWriteResult:
    metadata: dict[str, object]

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", dict(self.metadata))


class V2MemoryWriteRuntime:
    """Apply Core-owned Memory write policy to one completed Contract-v2 request."""

    def __init__(
        self,
        *,
        extractor: MemoryExtractor | None = None,
        store: WritableMemoryStore | None = None,
        policy: MemoryWritePolicy | None = None,
        scope_resolver: MemoryScopeResolver | None = None,
        explicit_intent_verifier: ExplicitMemoryIntentVerifier | None = None,
        memory_id_factory: IdFactory | None = None,
        mutation_id_factory: IdFactory | None = None,
        clock: Clock | None = None,
        max_candidates: int = 8,
        max_content_chars: int = 2000,
        max_metadata_keys: int = 16,
        max_metadata_bytes: int = 4000,
        max_auto_mutations: int = 1,
    ) -> None:
        self.extractor = extractor
        self.store = store
        self.policy = policy or MemoryWritePolicy()
        self.scope_resolver = scope_resolver or MetadataMemoryScopeResolver()
        self.explicit_intent_verifier = explicit_intent_verifier
        self.memory_id_factory = memory_id_factory or _uuid
        self.mutation_id_factory = mutation_id_factory or _uuid
        self.clock = clock or _utc_now
        self.max_candidates = _limit("max_candidates", max_candidates)
        self.max_content_chars = _limit("max_content_chars", max_content_chars)
        self.max_metadata_keys = _limit("max_metadata_keys", max_metadata_keys)
        self.max_metadata_bytes = _limit("max_metadata_bytes", max_metadata_bytes)
        self.max_auto_mutations = _limit("max_auto_mutations", max_auto_mutations)

    async def process(
        self,
        request: CoreRequestV2,
        *,
        final_text: str,
    ) -> V2MemoryWriteResult:
        if not isinstance(request, CoreRequestV2):
            raise TypeError("V2 Memory write runtime requires CoreRequestV2")

        try:
            scopes = self.scope_resolver.resolve(request)
        except CoreError as exc:
            metadata = _base_metadata(status="error")
            metadata["error_code"] = exc.code
            return V2MemoryWriteResult(metadata)
        except Exception:
            metadata = _base_metadata(status="error")
            metadata["error_code"] = "memory_scope_resolver_error"
            return V2MemoryWriteResult(metadata)

        if not scopes or self.extractor is None or self.store is None:
            return V2MemoryWriteResult(_base_metadata(scopes, status="disabled"))

        extraction_request = MemoryExtractionRequest.from_core_request(
            request,
            final_text=str(final_text or ""),
        )
        try:
            raw_candidates = await self.extractor.extract(extraction_request)
        except Exception:
            metadata = _base_metadata(scopes, status="error")
            metadata["error_code"] = "memory_extraction_error"
            return V2MemoryWriteResult(metadata)

        try:
            batch = validate_extraction_batch(
                raw_candidates,
                allowed_scopes=scopes,
                max_candidates=self.max_candidates,
                max_content_chars=self.max_content_chars,
                max_metadata_keys=self.max_metadata_keys,
                max_metadata_bytes=self.max_metadata_bytes,
            )
        except CoreError as exc:
            metadata = _base_metadata(scopes, status="error")
            metadata["error_code"] = exc.code
            return V2MemoryWriteResult(metadata)
        except Exception:
            metadata = _base_metadata(scopes, status="error")
            metadata["error_code"] = "memory_extraction_invalid_result"
            return V2MemoryWriteResult(metadata)

        metadata = _base_metadata(scopes)
        metadata["extracted"] = len(batch.candidates)
        metadata["duplicate_candidates"] = batch.duplicate_candidates
        decisions: list[dict[str, object]] = metadata["decisions"]  # type: ignore[assignment]
        pending: list[dict[str, object]] = metadata["pending"]  # type: ignore[assignment]

        targets: tuple[MemoryItem, ...] = ()
        if any(
            candidate.operation in {MemoryMutationOperation.SUPERSEDE, MemoryMutationOperation.DELETE}
            for candidate in batch.candidates
        ):
            try:
                raw_items = await self.store.list_items(scopes)
                targets = tuple(raw_items)
            except Exception:
                metadata["status"] = "error"
                metadata["error_code"] = "memory_store_read_error"
                return V2MemoryWriteResult(metadata)
            if any(not isinstance(item, MemoryItem) for item in targets):
                metadata["status"] = "error"
                metadata["error_code"] = "memory_store_invalid_result"
                return V2MemoryWriteResult(metadata)

        applied = 0
        for candidate in batch.candidates:
            fingerprint = candidate_fingerprint(candidate)
            target, target_error = self._resolve_target(candidate, targets)
            if target_error is not None:
                metadata["failed"] = int(metadata["failed"]) + 1
                decisions.append(
                    {
                        "candidate_fingerprint": fingerprint,
                        "operation": candidate.operation.value,
                        "scope": candidate.scope,
                        "status": "failed",
                        "error_code": target_error,
                    }
                )
                continue

            origin = candidate.origin
            if origin is MemoryProposalOrigin.USER_EXPLICIT:
                if self.explicit_intent_verifier is None:
                    origin = MemoryProposalOrigin.MODEL_INFERRED
                else:
                    try:
                        verified = bool(
                            self.explicit_intent_verifier.is_explicit(request, candidate)
                        )
                    except Exception:
                        metadata["failed"] = int(metadata["failed"]) + 1
                        decisions.append(
                            {
                                "candidate_fingerprint": fingerprint,
                                "operation": candidate.operation.value,
                                "scope": candidate.scope,
                                "status": "failed",
                                "error_code": "memory_verifier_error",
                            }
                        )
                        continue
                    if not verified:
                        origin = MemoryProposalOrigin.MODEL_INFERRED

            source = MemorySource(
                kind="conversation_message",
                reference=f"message:{request.message_id}",
                conversation_id=request.conversation_id,
                message_id=request.message_id,
            )
            try:
                proposal = MemoryWriteProposal(
                    operation=candidate.operation,
                    scope=candidate.scope,
                    origin=origin,
                    source=source,
                    kind=candidate.kind,
                    content=candidate.content,
                    sensitivity=candidate.sensitivity,
                    confidence=candidate.confidence,
                    target_id=candidate.target_id,
                    metadata=dict(candidate.metadata),
                )
                decision = self.policy.evaluate(proposal, target=target)
            except Exception:
                metadata["failed"] = int(metadata["failed"]) + 1
                decisions.append(
                    {
                        "candidate_fingerprint": fingerprint,
                        "operation": candidate.operation.value,
                        "scope": candidate.scope,
                        "status": "failed",
                        "error_code": "memory_policy_error",
                    }
                )
                continue

            record: dict[str, object] = {
                "candidate_fingerprint": fingerprint,
                "proposal_fingerprint": decision.proposal_fingerprint,
                "operation": candidate.operation.value,
                "scope": candidate.scope,
                "kind": None if candidate.kind is None else candidate.kind.value,
                "disposition": decision.disposition.value,
                "reason_code": decision.reason_code,
            }

            if decision.disposition is MemoryWriteDisposition.DENY:
                metadata["denied"] = int(metadata["denied"]) + 1
                record["status"] = "denied"
                decisions.append(record)
                continue

            if decision.disposition is MemoryWriteDisposition.REQUIRE_CONSENT:
                metadata["pending_consent"] = int(metadata["pending_consent"]) + 1
                record["status"] = "pending_consent"
                decisions.append(record)
                descriptor: dict[str, object] = {
                    "proposal_fingerprint": decision.proposal_fingerprint,
                    "operation": candidate.operation.value,
                    "scope": candidate.scope,
                    "kind": None if candidate.kind is None else candidate.kind.value,
                }
                if candidate.sensitivity is MemorySensitivity.STANDARD and candidate.content is not None:
                    descriptor["content"] = candidate.content
                pending.append(descriptor)
                continue

            if applied >= self.max_auto_mutations:
                metadata["omitted_by_mutation_budget"] = int(
                    metadata["omitted_by_mutation_budget"]
                ) + 1
                record["status"] = "omitted_by_mutation_budget"
                decisions.append(record)
                continue

            try:
                plan = self.policy.authorize(
                    proposal,
                    decision,
                    user_consented=decision.explicit_user_consent,
                    target=target,
                    memory_id_factory=self.memory_id_factory,
                    mutation_id_factory=self.mutation_id_factory,
                    now=str(self.clock()),
                )
            except CoreError as exc:
                metadata["failed"] = int(metadata["failed"]) + 1
                record["status"] = "failed"
                record["error_code"] = exc.code
                decisions.append(record)
                continue
            except Exception:
                metadata["failed"] = int(metadata["failed"]) + 1
                record["status"] = "failed"
                record["error_code"] = "memory_write_authorization_error"
                decisions.append(record)
                continue

            try:
                await self.store.apply_mutation(plan)
            except Exception:
                metadata["status"] = "error"
                metadata["failed"] = int(metadata["failed"]) + 1
                record["status"] = "failed"
                record["error_code"] = "memory_store_apply_error"
                decisions.append(record)
                break

            applied += 1
            metadata["applied"] = applied
            record["status"] = "applied"
            record["mutation_id"] = plan.mutation_id
            if plan.item is not None:
                record["memory_id"] = plan.item.id
            decisions.append(record)

        return V2MemoryWriteResult(metadata)

    @staticmethod
    def _resolve_target(
        candidate: MemoryExtractionCandidate,
        targets: tuple[MemoryItem, ...],
    ) -> tuple[MemoryItem | None, str | None]:
        if candidate.operation is MemoryMutationOperation.CREATE:
            return None, None

        matching_id = [item for item in targets if item.id == candidate.target_id]
        if not matching_id:
            return None, "memory_target_missing"

        same_scope = [item for item in matching_id if item.scope == candidate.scope]
        if not same_scope:
            return None, "memory_target_cross_scope"
        if len(same_scope) != 1:
            return None, "memory_target_ambiguous"

        target = same_scope[0]
        if target.state is not MemoryState.ACTIVE:
            return None, "memory_target_not_active"
        return target, None


__all__ = ["V2MemoryWriteResult", "V2MemoryWriteRuntime"]
