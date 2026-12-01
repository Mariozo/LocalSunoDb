"""Host-neutral policy declarations and enforcement."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from .errors import CoreError, ErrorCategory
from .evidence import EvidenceEvaluation, EvidenceEvaluator, EvidenceItem, EvidenceRequirement


@dataclass(frozen=True)
class PolicySpec:
    """A reusable policy declaration evaluated by Core."""

    id: str
    evidence_requirements: tuple[EvidenceRequirement, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not str(self.id or "").strip():
            raise ValueError("Policy id must be a non-empty string")
        requirement_ids = [requirement.id for requirement in self.evidence_requirements]
        if len(requirement_ids) != len(set(requirement_ids)):
            raise ValueError("Policy evidence requirement ids must be unique")


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    policy_id: str
    evidence: tuple[EvidenceEvaluation, ...] = ()
    missing_requirement_ids: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()


class PolicyEngine:
    """Deterministically evaluate and enforce declared evidence requirements."""

    def __init__(self, evidence_evaluator: EvidenceEvaluator | None = None):
        self.evidence_evaluator = evidence_evaluator or EvidenceEvaluator()

    def evaluate(
        self,
        policy: PolicySpec,
        evidence_items: Iterable[EvidenceItem],
    ) -> PolicyDecision:
        items = tuple(evidence_items)
        evaluations = tuple(
            self.evidence_evaluator.evaluate(requirement, items)
            for requirement in policy.evidence_requirements
        )
        missing = tuple(
            evaluation.requirement_id
            for evaluation in evaluations
            if not evaluation.satisfied
        )
        reasons = tuple(
            reason
            for evaluation in evaluations
            if not evaluation.satisfied
            for reason in evaluation.reasons
        )
        return PolicyDecision(
            allowed=not missing,
            policy_id=policy.id,
            evidence=evaluations,
            missing_requirement_ids=missing,
            reasons=reasons,
        )

    def enforce(
        self,
        policy: PolicySpec,
        evidence_items: Iterable[EvidenceItem],
    ) -> PolicyDecision:
        decision = self.evaluate(policy, evidence_items)
        if decision.allowed:
            return decision
        missing = ", ".join(decision.missing_requirement_ids)
        raise CoreError(
            code="policy_evidence_required",
            category=ErrorCategory.INVALID_REQUEST,
            user_message="Required evidence is missing",
            retryable=False,
            diagnostic=f"policy={policy.id}; missing={missing}",
        )
