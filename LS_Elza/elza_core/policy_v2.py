"""Contract-v2 provenance adapter for existing Skill policy/evidence enforcement."""

from __future__ import annotations

from collections.abc import Iterable

from .contract_v2 import ProvenanceItemV2
from .evidence import EvidenceItem
from .model import SourceRef
from .policy import PolicyDecision
from .skills import SkillPolicyGate, SkillSelection, SkillSpec


def provenance_to_source_ref(item: ProvenanceItemV2) -> SourceRef:
    if not isinstance(item, ProvenanceItemV2):
        raise TypeError("V2 policy evidence requires ProvenanceItemV2")

    metadata = dict(item.metadata)
    if item.uri:
        metadata["url"] = item.uri
    if item.published_at:
        metadata["published_at"] = item.published_at
    if item.retrieved_at:
        metadata["retrieved_at"] = item.retrieved_at
    return SourceRef(
        id=item.id,
        kind=item.kind,
        label=item.label,
        detail=item.detail,
        metadata=metadata,
    )


def evidence_items_for_skill(
    skill: SkillSpec,
    provenance: Iterable[ProvenanceItemV2],
) -> tuple[EvidenceItem, ...]:
    if skill.policy is None:
        return ()

    seen: set[tuple[str, str]] = set()
    sources: list[SourceRef] = []
    for item in provenance:
        if not isinstance(item, ProvenanceItemV2):
            raise TypeError("V2 policy evidence requires ProvenanceItemV2")
        key = (item.id, item.kind)
        if key in seen:
            continue
        seen.add(key)
        sources.append(provenance_to_source_ref(item))

    source_tuple = tuple(sources)
    return tuple(
        EvidenceItem(
            requirement_id=requirement.id,
            sources=source_tuple,
        )
        for requirement in skill.policy.evidence_requirements
    )


class V2SkillPolicyReleaseGate:
    """Enforce one selected Skill policy against evidence actually accumulated by v2 execution."""

    def __init__(self, skill_policy_gate: SkillPolicyGate | None = None) -> None:
        self.skill_policy_gate = skill_policy_gate or SkillPolicyGate()

    def authorize(
        self,
        selection: SkillSelection | None,
        provenance: Iterable[ProvenanceItemV2],
    ) -> PolicyDecision | None:
        if selection is None:
            return None
        items = evidence_items_for_skill(selection.skill, provenance)
        return self.skill_policy_gate.authorize(selection.skill, items)
