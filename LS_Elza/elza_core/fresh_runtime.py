"""Dormant Core-side fresh-web preflight for Contract-v2 async execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .async_operations import AsyncCancellationToken
from .async_tools import AsyncToolRegistry
from .contract_v2 import CoreRequestV2, ProvenanceItemV2, ToolResultV2, ToolTraceEntry
from .errors import CoreError, ErrorCategory
from .fresh_information import (
    FreshInformationContext,
    FreshInformationDecision,
    FreshInformationRouter,
)
from .tools.contracts import ToolCall as RuntimeToolCall
from .web_search import WEB_SEARCH_TOOL_ID, parse_web_search_result


@dataclass(frozen=True)
class FreshWebPlan:
    rule_id: str
    reason: str
    call: RuntimeToolCall
    declared_side_effect: str


@dataclass(frozen=True)
class FreshWebPreflightResult:
    call: RuntimeToolCall
    tool_result: ToolResultV2
    tool_trace: ToolTraceEntry
    provenance: tuple[ProvenanceItemV2, ...]
    assistant_message: dict[str, Any]
    tool_message: dict[str, Any]
    rule_id: str
    reason: str


class FreshWebPreflight:
    """Resolve and execute one explicitly selected canonical web-search preflight."""

    def prepare(
        self,
        request: CoreRequestV2,
        router: FreshInformationRouter,
    ) -> FreshWebPlan | None:
        decision = router.resolve(
            FreshInformationContext(
                message=request.message,
                language=request.language,
                metadata=dict(request.metadata),
            )
        )
        return self.prepare_decision(request, decision)

    def prepare_decision(
        self,
        request: CoreRequestV2,
        decision: FreshInformationDecision,
    ) -> FreshWebPlan | None:
        """Validate and materialize an already-resolved fresh-information decision."""
        if not isinstance(decision, FreshInformationDecision):
            raise TypeError("Fresh web preflight requires FreshInformationDecision")
        if decision.web_search is None:
            return None

        if WEB_SEARCH_TOOL_ID not in request.capabilities:
            raise CoreError(
                code="fresh_web_capability_unavailable",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Fresh web information is required but the capability is unavailable",
                retryable=False,
            )

        matching = [tool for tool in request.tools if tool.id == WEB_SEARCH_TOOL_ID]
        if not matching:
            raise CoreError(
                code="fresh_web_tool_undeclared",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Fresh web information is required but web_search is not declared",
                retryable=False,
            )
        if len(matching) > 1:
            raise CoreError(
                code="duplicate_tool_declaration",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Request contains duplicate tool declarations",
                retryable=False,
            )

        declaration = matching[0]
        if declaration.side_effect != "READ":
            raise CoreError(
                code="fresh_web_tool_policy_mismatch",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Fresh web search must be declared as a READ tool",
                retryable=False,
            )

        return FreshWebPlan(
            rule_id=decision.rule_id,
            reason=decision.reason,
            call=RuntimeToolCall(
                id=f"fresh-web:{request.request_id}",
                tool_id=WEB_SEARCH_TOOL_ID,
                arguments=decision.web_search.to_arguments(),
            ),
            declared_side_effect=declaration.side_effect,
        )

    async def execute(
        self,
        plan: FreshWebPlan,
        *,
        registry: AsyncToolRegistry | None,
        cancel_token: AsyncCancellationToken,
    ) -> FreshWebPreflightResult:
        if registry is None:
            raise CoreError(
                code="async_tool_not_registered",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool is not registered for async execution",
                retryable=False,
                diagnostic=f"tool_id={WEB_SEARCH_TOOL_ID}",
            )

        runtime_result = await registry.execute(
            plan.call,
            declared_side_effect=plan.declared_side_effect,
            cancel_token=cancel_token,
        )
        parsed = parse_web_search_result(runtime_result.output)
        provenance = tuple(self._provenance(source) for source in parsed.sources)
        metadata = dict(runtime_result.metadata)
        if plan.rule_id:
            metadata.setdefault("fresh_information_rule", plan.rule_id)
        if plan.reason:
            metadata.setdefault("fresh_information_reason", plan.reason)

        tool_result = ToolResultV2(
            call_id=runtime_result.call_id,
            output=parsed.output,
            provenance=provenance,
            metadata=metadata,
        )
        tool_trace = ToolTraceEntry(
            call_id=plan.call.id,
            tool_id=WEB_SEARCH_TOOL_ID,
            status="completed",
            metadata=metadata,
        )
        return FreshWebPreflightResult(
            call=plan.call,
            tool_result=tool_result,
            tool_trace=tool_trace,
            provenance=provenance,
            assistant_message={
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": plan.call.id,
                        "tool_id": WEB_SEARCH_TOOL_ID,
                        "arguments": dict(plan.call.arguments),
                    }
                ],
            },
            tool_message={
                "role": "tool",
                "call_id": runtime_result.call_id,
                "tool_id": WEB_SEARCH_TOOL_ID,
                "output": parsed.output,
            },
            rule_id=plan.rule_id,
            reason=plan.reason,
        )

    @staticmethod
    def _provenance(source) -> ProvenanceItemV2:
        metadata = dict(source.metadata)
        return ProvenanceItemV2(
            id=source.id,
            kind=source.kind,
            label=source.label,
            uri=str(metadata.get("url", "")),
            detail=source.detail,
            published_at=str(metadata.get("published_at", "")),
            retrieved_at=str(metadata.get("retrieved_at", "")),
            metadata=metadata,
        )
