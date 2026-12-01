"""Unified host-neutral decision model for Contract-v2 execution."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .context import ElzaContext, HostRef, RequestHints, SurfaceRef
from .contract_v2 import CONTRACT_VERSION_V2, CoreRequestV2
from .errors import CoreError, ErrorCategory
from .fresh_information import (
    FreshInformationContext,
    FreshInformationDecision,
    FreshInformationRouter,
)
from .skills import SkillRouter, SkillSelection


class V2ExecutionMode(str, Enum):
    PROVIDER = "PROVIDER"
    FRESH_WEB = "FRESH_WEB"
    CLARIFY = "CLARIFY"
    BLOCK = "BLOCK"


@dataclass(frozen=True)
class V2DecisionContext:
    message: str
    language: str
    capabilities: tuple[str, ...] = ()
    tool_ids: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class V2RuleMatch:
    mode: V2ExecutionMode
    score: int
    reason: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.score, bool) or not isinstance(self.score, int) or not 1 <= self.score <= 100:
            raise ValueError("V2 route match score must be between 1 and 100")


@dataclass(frozen=True)
class V2OrchestrationDecision:
    mode: V2ExecutionMode
    reason: str = ""
    skill_selection: SkillSelection | None = None
    fresh_decision: FreshInformationDecision | None = None
    rule_id: str = ""


V2DecisionRule = Callable[[V2DecisionContext], V2RuleMatch | None]


class V2DecisionEngine:
    """Choose an initial v2 execution path without availability-driven tool routing."""

    def __init__(
        self,
        *,
        skill_router: SkillRouter | None = None,
        fresh_information_router: FreshInformationRouter | None = None,
    ) -> None:
        self.skill_router = skill_router
        self.fresh_information_router = fresh_information_router
        self._rules: dict[str, V2DecisionRule] = {}

    def register(self, rule_id: str, rule: V2DecisionRule) -> None:
        normalized_id = str(rule_id or "").strip()
        if not normalized_id:
            raise ValueError("V2 route rule id must not be blank")
        if normalized_id in self._rules:
            raise ValueError(f"V2 route rule already registered: {normalized_id}")
        if not callable(rule):
            raise TypeError("V2 route rule must be callable")
        self._rules[normalized_id] = rule

    def decide(self, request: CoreRequestV2) -> V2OrchestrationDecision:
        if not isinstance(request, CoreRequestV2):
            raise TypeError("V2 decision engine requires CoreRequestV2")

        if not str(request.message or "").strip():
            return V2OrchestrationDecision(
                mode=V2ExecutionMode.CLARIFY,
                reason="empty request",
            )

        skill_selection = self._select_skill(request)
        explicit = self._resolve_explicit(request)
        if explicit is not None:
            rule_id, match = explicit
            return V2OrchestrationDecision(
                mode=match.mode,
                reason=match.reason,
                skill_selection=skill_selection,
                rule_id=rule_id,
            )

        fresh_decision = self._resolve_fresh(request)
        if fresh_decision is not None:
            return V2OrchestrationDecision(
                mode=V2ExecutionMode.FRESH_WEB,
                reason=fresh_decision.reason,
                skill_selection=skill_selection,
                fresh_decision=fresh_decision,
                rule_id=fresh_decision.rule_id,
            )

        return V2OrchestrationDecision(
            mode=V2ExecutionMode.PROVIDER,
            reason="provider response required",
            skill_selection=skill_selection,
        )

    def _resolve_explicit(self, request: CoreRequestV2) -> tuple[str, V2RuleMatch] | None:
        matches: list[tuple[str, V2RuleMatch]] = []
        base_context = V2DecisionContext(
            message=request.message,
            language=request.language,
            capabilities=tuple(request.capabilities),
            tool_ids=tuple(tool.id for tool in request.tools),
            metadata=copy.deepcopy(request.metadata),
        )
        for rule_id, rule in self._rules.items():
            isolated = V2DecisionContext(
                message=base_context.message,
                language=base_context.language,
                capabilities=base_context.capabilities,
                tool_ids=base_context.tool_ids,
                metadata=copy.deepcopy(base_context.metadata),
            )
            try:
                result = rule(isolated)
            except CoreError:
                raise
            except Exception as exc:
                raise CoreError(
                    code="v2_route_rule_error",
                    category=ErrorCategory.INTERNAL,
                    user_message="V2 routing rule failed",
                    retryable=False,
                    diagnostic=f"rule_id={rule_id}; {type(exc).__name__}: {exc}",
                ) from exc
            if result is None:
                continue
            if not isinstance(result, V2RuleMatch):
                raise CoreError(
                    code="v2_route_invalid_rule_result",
                    category=ErrorCategory.INTERNAL,
                    user_message="V2 routing rule returned an invalid result",
                    retryable=False,
                    diagnostic=f"rule_id={rule_id}; result_type={type(result).__name__}",
                )
            if result.mode not in {V2ExecutionMode.CLARIFY, V2ExecutionMode.BLOCK}:
                raise CoreError(
                    code="v2_route_invalid_rule_result",
                    category=ErrorCategory.INVALID_REQUEST,
                    user_message="V2 explicit route rules may only clarify or block",
                    retryable=False,
                    diagnostic=f"rule_id={rule_id}; mode={result.mode.value}",
                )
            matches.append((rule_id, result))

        if not matches:
            return None
        top_score = max(match.score for _, match in matches)
        top = [(rule_id, match) for rule_id, match in matches if match.score == top_score]
        if len(top) > 1:
            ids = ",".join(sorted(rule_id for rule_id, _ in top))
            raise CoreError(
                code="v2_route_ambiguous",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="More than one V2 route rule matches equally",
                retryable=False,
                diagnostic=f"score={top_score}; rules={ids}",
            )
        return top[0]

    def _resolve_fresh(self, request: CoreRequestV2) -> FreshInformationDecision | None:
        if self.fresh_information_router is None:
            return None
        decision = self.fresh_information_router.resolve(
            FreshInformationContext(
                message=request.message,
                language=request.language,
                metadata=copy.deepcopy(request.metadata),
            )
        )
        return decision if decision.web_search is not None else None

    def _select_skill(self, request: CoreRequestV2) -> SkillSelection | None:
        if self.skill_router is None:
            return None
        context = ElzaContext(
            schema_version=CONTRACT_VERSION_V2,
            host=HostRef(id="contract-v2", version=CONTRACT_VERSION_V2),
            surface=SurfaceRef(id="contract-v2", label="Contract v2"),
            attributes=tuple(request.metadata.items()),
            capabilities=tuple(request.capabilities),
            available_tools=tuple(tool.id for tool in request.tools),
            request_hints=RequestHints(language=request.language),
        )
        return self.skill_router.select(request.message, context)
