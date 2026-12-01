"""Host-neutral side-effect policy, confirmation and governed action execution."""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from .errors import CoreError, ErrorCategory
from .tools.contracts import SideEffectLevel, ToolCall, ToolHandler, ToolResult, ToolSpec


class ActionDisposition(str, Enum):
    ALLOW = "ALLOW"
    REQUIRE_CONFIRMATION = "REQUIRE_CONFIRMATION"
    DENY = "DENY"


_DEFAULT_DISPOSITIONS = {
    SideEffectLevel.NONE: ActionDisposition.ALLOW,
    SideEffectLevel.READ: ActionDisposition.ALLOW,
    SideEffectLevel.WRITE: ActionDisposition.REQUIRE_CONFIRMATION,
    SideEffectLevel.DESTRUCTIVE: ActionDisposition.REQUIRE_CONFIRMATION,
}


@dataclass(frozen=True)
class ActionPolicySpec:
    dispositions: dict[SideEffectLevel, ActionDisposition] = field(default_factory=dict)
    denied_tool_ids: frozenset[str] = frozenset()

    def disposition_for(self, spec: ToolSpec) -> ActionDisposition:
        if spec.id in self.denied_tool_ids:
            return ActionDisposition.DENY
        return self.dispositions.get(spec.side_effect, _DEFAULT_DISPOSITIONS[spec.side_effect])


@dataclass(frozen=True)
class ActionPlan:
    action_id: str
    call: ToolCall
    tool_id: str
    side_effect: SideEffectLevel
    disposition: ActionDisposition
    confirmation_id: str | None
    fingerprint: str


@dataclass(frozen=True)
class ActionReceipt:
    action_id: str
    tool_id: str
    side_effect: SideEffectLevel
    confirmation_required: bool
    confirmed: bool

    def to_metadata(self) -> dict[str, object]:
        return {
            "action_id": self.action_id,
            "side_effect": self.side_effect.value,
            "confirmation_required": self.confirmation_required,
            "confirmed": self.confirmed,
        }


@dataclass(frozen=True)
class _IssuedPlanState:
    tool_id: str
    side_effect: SideEffectLevel
    disposition: ActionDisposition
    confirmation_id: str | None
    fingerprint: str


@dataclass
class _ConfirmationState:
    action_id: str
    fingerprint: str
    confirmed: bool = False
    consumed: bool = False


IdFactory = Callable[[], str]


def _default_id() -> str:
    return uuid.uuid4().hex


def _fingerprint(call: ToolCall, side_effect: SideEffectLevel) -> str:
    payload = {
        "call_id": call.id,
        "tool_id": call.tool_id,
        "arguments": call.arguments,
        "side_effect": side_effect.value,
    }
    try:
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CoreError(
            code="action_arguments_not_serializable",
            category=ErrorCategory.INVALID_REQUEST,
            user_message="Action arguments are not serializable",
            retryable=False,
            diagnostic=str(exc),
        ) from exc
    return hashlib.sha256(encoded).hexdigest()


class ActionController:
    """Govern ToolCall execution without changing the extracted ToolRuntime baseline."""

    def __init__(
        self,
        policy: ActionPolicySpec | None = None,
        *,
        action_id_factory: IdFactory = _default_id,
        confirmation_id_factory: IdFactory = _default_id,
    ):
        self.policy = policy or ActionPolicySpec()
        self._action_id_factory = action_id_factory
        self._confirmation_id_factory = confirmation_id_factory
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, ToolHandler] = {}
        self._plans: dict[str, _IssuedPlanState] = {}
        self._confirmations: dict[str, _ConfirmationState] = {}

    def register_spec(self, spec: ToolSpec) -> None:
        """Register policy/schema for a tool whose execution may live in another runtime."""
        spec.validate_schema_policy()
        if spec.id in self._specs:
            raise ValueError(f"Tool already registered: {spec.id}")
        self._specs[spec.id] = spec

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        self.register_spec(spec)
        self._handlers[spec.id] = handler

    def plan(self, call: ToolCall) -> ActionPlan:
        spec = self._specs.get(call.tool_id)
        if spec is None:
            raise CoreError(
                code="action_tool_not_registered",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Tool is not registered",
                retryable=False,
                diagnostic=f"tool_id={call.tool_id}",
            )

        disposition = self.policy.disposition_for(spec)
        if disposition is ActionDisposition.DENY:
            raise CoreError(
                code="action_denied",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action is denied by policy",
                retryable=False,
                diagnostic=f"tool_id={call.tool_id}; side_effect={spec.side_effect.value}",
            )

        snapshot = ToolCall(
            id=str(call.id),
            tool_id=str(call.tool_id),
            arguments=copy.deepcopy(call.arguments),
        )
        fingerprint = _fingerprint(snapshot, spec.side_effect)
        action_id = self._new_unique_action_id()
        confirmation_id: str | None = None

        if disposition is ActionDisposition.REQUIRE_CONFIRMATION:
            confirmation_id = self._new_unique_confirmation_id()
            self._confirmations[confirmation_id] = _ConfirmationState(
                action_id=action_id,
                fingerprint=fingerprint,
            )

        self._plans[action_id] = _IssuedPlanState(
            tool_id=spec.id,
            side_effect=spec.side_effect,
            disposition=disposition,
            confirmation_id=confirmation_id,
            fingerprint=fingerprint,
        )
        return ActionPlan(
            action_id=action_id,
            call=snapshot,
            tool_id=spec.id,
            side_effect=spec.side_effect,
            disposition=disposition,
            confirmation_id=confirmation_id,
            fingerprint=fingerprint,
        )

    def confirm(self, confirmation_id: str) -> None:
        state = self._confirmations.get(str(confirmation_id or ""))
        if state is None:
            raise CoreError(
                code="action_confirmation_unknown",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action confirmation is unknown",
                retryable=False,
                diagnostic=f"confirmation_id={confirmation_id}",
            )
        if state.consumed:
            raise CoreError(
                code="action_confirmation_consumed",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action confirmation has already been consumed",
                retryable=False,
                diagnostic=f"confirmation_id={confirmation_id}",
            )
        state.confirmed = True

    def authorize(self, plan: ActionPlan) -> ActionReceipt:
        """Consume an issued authorization without executing a synchronous handler."""
        self._validate_issued_plan(plan)
        current_fingerprint = _fingerprint(plan.call, plan.side_effect)
        if current_fingerprint != plan.fingerprint:
            raise CoreError(
                code="action_changed_after_authorization",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action changed after authorization",
                retryable=False,
                diagnostic=f"action_id={plan.action_id}",
            )

        confirmed = False
        if plan.disposition is ActionDisposition.REQUIRE_CONFIRMATION:
            state = self._confirmation_state_for(plan)
            if state.consumed:
                raise CoreError(
                    code="action_confirmation_consumed",
                    category=ErrorCategory.INVALID_REQUEST,
                    user_message="Action confirmation has already been consumed",
                    retryable=False,
                    diagnostic=f"action_id={plan.action_id}",
                )
            if not state.confirmed:
                raise CoreError(
                    code="action_confirmation_required",
                    category=ErrorCategory.INVALID_REQUEST,
                    user_message="Action requires confirmation",
                    retryable=False,
                    diagnostic=f"action_id={plan.action_id}",
                )
            state.consumed = True
            confirmed = True
        elif plan.disposition is ActionDisposition.DENY:
            raise CoreError(
                code="action_denied",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action is denied by policy",
                retryable=False,
                diagnostic=f"action_id={plan.action_id}",
            )

        return ActionReceipt(
            action_id=plan.action_id,
            tool_id=plan.tool_id,
            side_effect=plan.side_effect,
            confirmation_required=(plan.disposition is ActionDisposition.REQUIRE_CONFIRMATION),
            confirmed=confirmed,
        )

    def execute(self, plan: ActionPlan) -> ToolResult:
        spec = self._specs.get(plan.tool_id)
        handler = self._handlers.get(plan.tool_id)
        if spec is None or handler is None:
            raise CoreError(
                code="action_tool_not_registered",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Tool is not registered",
                retryable=False,
                diagnostic=f"tool_id={plan.tool_id}",
            )

        receipt = self.authorize(plan)
        result = handler(copy.deepcopy(plan.call.arguments))
        if len(str(result.output)) > spec.max_output_chars:
            raise CoreError(
                code="action_output_exceeds_policy",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool output exceeds policy",
                retryable=False,
                diagnostic=f"tool_id={plan.tool_id}; max_output_chars={spec.max_output_chars}",
            )

        metadata = dict(result.metadata)
        metadata.update(receipt.to_metadata())
        return ToolResult(
            call_id=result.call_id,
            output=result.output,
            sources=result.sources,
            metadata=metadata,
        )

    def _validate_issued_plan(self, plan: ActionPlan) -> None:
        issued = self._plans.get(plan.action_id)
        if issued is None:
            raise CoreError(
                code="action_plan_unknown",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action plan is unknown",
                retryable=False,
                diagnostic=f"action_id={plan.action_id}",
            )
        if (
            issued.tool_id != plan.tool_id
            or issued.side_effect is not plan.side_effect
            or issued.disposition is not plan.disposition
            or issued.confirmation_id != plan.confirmation_id
            or issued.fingerprint != plan.fingerprint
        ):
            raise CoreError(
                code="action_plan_mismatch",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action plan does not match the issued authorization",
                retryable=False,
                diagnostic=f"action_id={plan.action_id}",
            )

    def _confirmation_state_for(self, plan: ActionPlan) -> _ConfirmationState:
        confirmation_id = plan.confirmation_id
        if not confirmation_id:
            raise CoreError(
                code="action_confirmation_required",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action requires confirmation",
                retryable=False,
                diagnostic=f"action_id={plan.action_id}",
            )
        state = self._confirmations.get(confirmation_id)
        if state is None:
            raise CoreError(
                code="action_confirmation_unknown",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action confirmation is unknown",
                retryable=False,
                diagnostic=f"confirmation_id={confirmation_id}",
            )
        if state.action_id != plan.action_id or state.fingerprint != plan.fingerprint:
            raise CoreError(
                code="action_changed_after_authorization",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action changed after authorization",
                retryable=False,
                diagnostic=f"action_id={plan.action_id}",
            )
        return state

    def _new_unique_action_id(self) -> str:
        action_id = str(self._action_id_factory())
        if not action_id or action_id in self._plans:
            raise CoreError(
                code="action_id_collision",
                category=ErrorCategory.INTERNAL,
                user_message="Could not allocate a unique action id",
                retryable=False,
            )
        return action_id

    def _new_unique_confirmation_id(self) -> str:
        confirmation_id = str(self._confirmation_id_factory())
        if not confirmation_id or confirmation_id in self._confirmations:
            raise CoreError(
                code="action_confirmation_id_collision",
                category=ErrorCategory.INTERNAL,
                user_message="Could not allocate a unique confirmation id",
                retryable=False,
            )
        return confirmation_id
