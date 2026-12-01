"""Deterministic Core-owned routing for explicitly configured fresh information."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .errors import CoreError, ErrorCategory
from .web_search import WebSearchRequest


@dataclass(frozen=True)
class FreshInformationContext:
    message: str
    language: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FreshInformationMatch:
    score: int
    web_search: WebSearchRequest
    reason: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.score, bool) or not isinstance(self.score, int) or not 1 <= self.score <= 100:
            raise ValueError("Fresh-information match score must be between 1 and 100")
        if not isinstance(self.web_search, WebSearchRequest):
            raise TypeError("Fresh-information match requires WebSearchRequest")


@dataclass(frozen=True)
class FreshInformationDecision:
    rule_id: str = ""
    score: int = 0
    web_search: WebSearchRequest | None = None
    reason: str = ""


FreshInformationRule = Callable[[FreshInformationContext], FreshInformationMatch | None]


class FreshInformationRouter:
    """Resolve the highest-scoring fresh-information rule without hidden tie-breaking."""

    def __init__(self) -> None:
        self._rules: dict[str, FreshInformationRule] = {}

    def register(self, rule_id: str, rule: FreshInformationRule) -> None:
        normalized_id = str(rule_id or "").strip()
        if not normalized_id:
            raise ValueError("Fresh-information rule id must not be blank")
        if normalized_id in self._rules:
            raise ValueError(f"Fresh-information rule already registered: {normalized_id}")
        if not callable(rule):
            raise TypeError("Fresh-information rule must be callable")
        self._rules[normalized_id] = rule

    def resolve(self, context: FreshInformationContext) -> FreshInformationDecision:
        if not isinstance(context, FreshInformationContext):
            raise TypeError("Fresh-information routing requires FreshInformationContext")

        matches: list[tuple[str, FreshInformationMatch]] = []
        for rule_id, rule in self._rules.items():
            isolated_context = FreshInformationContext(
                message=context.message,
                language=context.language,
                metadata=copy.deepcopy(context.metadata),
            )
            try:
                result = rule(isolated_context)
            except CoreError:
                raise
            except Exception as exc:
                raise CoreError(
                    code="fresh_information_match_error",
                    category=ErrorCategory.INTERNAL,
                    user_message="Fresh-information routing failed",
                    retryable=False,
                    diagnostic=f"rule_id={rule_id}; {type(exc).__name__}: {exc}",
                ) from exc

            if result is None:
                continue
            if not isinstance(result, FreshInformationMatch):
                raise CoreError(
                    code="fresh_information_match_invalid_result",
                    category=ErrorCategory.INTERNAL,
                    user_message="Fresh-information routing returned an invalid result",
                    retryable=False,
                    diagnostic=f"rule_id={rule_id}; result_type={type(result).__name__}",
                )
            matches.append((rule_id, result))

        if not matches:
            return FreshInformationDecision()

        top_score = max(match.score for _, match in matches)
        top_matches = [(rule_id, match) for rule_id, match in matches if match.score == top_score]
        if len(top_matches) > 1:
            tied_ids = ",".join(sorted(rule_id for rule_id, _ in top_matches))
            raise CoreError(
                code="fresh_information_route_ambiguous",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="More than one fresh-information rule matches equally",
                retryable=False,
                diagnostic=f"score={top_score}; rules={tied_ids}",
            )

        rule_id, match = top_matches[0]
        return FreshInformationDecision(
            rule_id=rule_id,
            score=match.score,
            web_search=match.web_search,
            reason=match.reason,
        )
