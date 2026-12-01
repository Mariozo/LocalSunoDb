"""Read-only bounded conversation context adapter for Contract-v2 execution."""

from __future__ import annotations

import copy
from dataclasses import dataclass

from .context_budget import ContextBudget
from .contract_v2 import CoreRequestV2
from .errors import CoreError, ErrorCategory
from .history import HistoryStore
from .model import Message, MessageState, Turn


@dataclass(frozen=True)
class V2ContextResult:
    messages: tuple[dict[str, str], ...]
    metadata: dict[str, object]


def _empty_metadata() -> dict[str, object]:
    return {
        "history_turns": 0,
        "history_chars": 0,
        "omitted_history_turns": 0,
        "included_turn_ids": [],
        "included_message_ids": [],
    }


class V2ConversationContext:
    """Build provider messages from persisted history without mutating or saving it."""

    def __init__(
        self,
        *,
        store: HistoryStore | None = None,
        budget: ContextBudget | None = None,
    ) -> None:
        self.store = store
        self.budget = budget or ContextBudget()

    def build(self, request: CoreRequestV2) -> V2ContextResult:
        if not isinstance(request, CoreRequestV2):
            raise TypeError("V2 conversation context requires CoreRequestV2")

        fallback = V2ContextResult(
            messages=({"role": "user", "content": request.message},),
            metadata=_empty_metadata(),
        )
        if self.store is None:
            return fallback

        loaded = self.store.load(request.conversation_id)
        if loaded is None:
            return fallback
        if loaded.id != request.conversation_id:
            raise self._conflict(request, "loaded conversation id does not match request")

        snapshot = copy.deepcopy(loaded)
        current = snapshot.get_message(request.message_id)
        if current is None:
            self._append_ephemeral_current(snapshot, request)
        else:
            self._validate_existing_current(snapshot, request, current)

        try:
            window = self.budget.build(snapshot, request.message_id)
        except CoreError:
            raise
        except Exception as exc:
            raise self._conflict(
                request,
                f"could not build bounded context: {type(exc).__name__}: {exc}",
            ) from exc

        return V2ContextResult(
            messages=window.messages,
            metadata=window.to_metadata(),
        )

    def _append_ephemeral_current(self, conversation, request: CoreRequestV2) -> None:
        existing_turn_ids = {turn.id for turn in conversation.turns}
        base_turn_id = f"v2-request:{request.request_id}:{request.message_id}"
        turn_id = base_turn_id
        suffix = 1
        while turn_id in existing_turn_ids:
            suffix += 1
            turn_id = f"{base_turn_id}:{suffix}"

        created_at = conversation.updated_at or conversation.created_at
        turn = Turn(
            id=turn_id,
            conversation_id=request.conversation_id,
            created_at=created_at,
            message_ids=[request.message_id],
        )
        message = Message(
            id=request.message_id,
            conversation_id=request.conversation_id,
            turn_id=turn_id,
            role="user",
            content=request.message,
            created_at=created_at,
            state=MessageState.COMPLETED,
        )
        conversation.turns.append(turn)
        conversation.messages.append(message)

    def _validate_existing_current(
        self,
        conversation,
        request: CoreRequestV2,
        current: Message,
    ) -> None:
        if (
            current.conversation_id != request.conversation_id
            or current.role != "user"
            or current.state is not MessageState.COMPLETED
            or current.content != request.message
        ):
            raise self._conflict(request, "existing current message does not match request")

        matching_turns = [turn for turn in conversation.turns if turn.id == current.turn_id]
        if len(matching_turns) != 1 or request.message_id not in matching_turns[0].message_ids:
            raise self._conflict(request, "existing current message has invalid turn linkage")

    @staticmethod
    def _conflict(request: CoreRequestV2, detail: str) -> CoreError:
        return CoreError(
            code="conversation_message_conflict",
            category=ErrorCategory.INVALID_REQUEST,
            user_message="Conversation history conflicts with the current request",
            retryable=False,
            diagnostic=(
                f"conversation_id={request.conversation_id}; "
                f"message_id={request.message_id}; {detail}"
            ),
        )
