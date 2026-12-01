"""Host-neutral Skill declarations, routing and policy gating."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .context import ElzaContext
from .errors import CoreError, ErrorCategory
from .evidence import EvidenceItem
from .policy import PolicyDecision, PolicyEngine, PolicySpec


@dataclass(frozen=True)
class SkillSpec:
    id: str
    description: str
    policy: PolicySpec | None = None
    priority: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not str(self.id or "").strip():
            raise ValueError("Skill id must be a non-empty string")
        if not str(self.description or "").strip():
            raise ValueError("Skill description must be a non-empty string")


@dataclass(frozen=True)
class SkillMatch:
    score: int
    reason: str = ""

    def __post_init__(self) -> None:
        if not 1 <= self.score <= 100:
            raise ValueError("Skill match score must be between 1 and 100")


@dataclass(frozen=True)
class SkillSelection:
    skill: SkillSpec
    score: int
    reason: str = ""


SkillMatcher = Callable[[str, ElzaContext], SkillMatch | None]


@dataclass(frozen=True)
class _RegisteredSkill:
    skill: SkillSpec
    matcher: SkillMatcher


class SkillRouter:
    """Deterministic Skill router independent from client/host identity."""

    def __init__(self):
        self._skills: dict[str, _RegisteredSkill] = {}

    def register(self, skill: SkillSpec, matcher: SkillMatcher) -> None:
        if skill.id in self._skills:
            raise ValueError(f"Skill already registered: {skill.id}")
        self._skills[skill.id] = _RegisteredSkill(skill=skill, matcher=matcher)

    def select(self, text: str, context: ElzaContext) -> SkillSelection | None:
        matches: list[SkillSelection] = []
        for registered in self._skills.values():
            try:
                match = registered.matcher(text, context)
            except CoreError:
                raise
            except Exception as exc:
                raise CoreError(
                    code="skill_match_error",
                    category=ErrorCategory.INTERNAL,
                    user_message="Skill matching failed",
                    retryable=False,
                    diagnostic=f"skill={registered.skill.id}; error={exc}",
                ) from exc

            if match is None:
                continue
            if not isinstance(match, SkillMatch):
                raise CoreError(
                    code="skill_match_invalid_result",
                    category=ErrorCategory.INTERNAL,
                    user_message="Skill matcher returned an invalid result",
                    retryable=False,
                    diagnostic=f"skill={registered.skill.id}",
                )
            matches.append(
                SkillSelection(
                    skill=registered.skill,
                    score=match.score,
                    reason=match.reason,
                )
            )

        if not matches:
            return None

        matches.sort(
            key=lambda selection: (selection.score, selection.skill.priority),
            reverse=True,
        )
        winner = matches[0]
        tied = [
            selection
            for selection in matches
            if selection.score == winner.score
            and selection.skill.priority == winner.skill.priority
        ]
        if len(tied) > 1:
            ids = ", ".join(sorted(selection.skill.id for selection in tied))
            raise CoreError(
                code="skill_route_ambiguous",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="More than one Skill matches the request equally",
                retryable=False,
                diagnostic=f"skills={ids}; score={winner.score}; priority={winner.skill.priority}",
            )
        return winner


class SkillPolicyGate:
    """Enforce the selected Skill's declared policy before release."""

    def __init__(self, policy_engine: PolicyEngine | None = None):
        self.policy_engine = policy_engine or PolicyEngine()

    def authorize(
        self,
        skill: SkillSpec,
        evidence_items: Iterable[EvidenceItem],
    ) -> PolicyDecision:
        if skill.policy is None:
            return PolicyDecision(
                allowed=True,
                policy_id="",
                evidence=(),
                missing_requirement_ids=(),
                reasons=(),
            )
        return self.policy_engine.enforce(skill.policy, evidence_items)
