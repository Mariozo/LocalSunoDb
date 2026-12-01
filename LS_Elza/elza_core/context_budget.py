"""Deterministic provider-context selection from Core conversation history."""

from __future__ import annotations

from dataclasses import dataclass

from .model import Conversation, Message, MessageState


@dataclass(frozen=True)
class ProviderContextWindow:
    messages: tuple[dict[str, str], ...]
    included_turn_ids: tuple[str, ...] = ()
    included_message_ids: tuple[str, ...] = ()
    omitted_history_turns: int = 0
    history_chars: int = 0
    history_turns: int = 0

    def to_metadata(self) -> dict[str, object]:
        return {
            "history_turns": self.history_turns,
            "history_chars": self.history_chars,
            "omitted_history_turns": self.omitted_history_turns,
            "included_turn_ids": list(self.included_turn_ids),
            "included_message_ids": list(self.included_message_ids),
        }


@dataclass(frozen=True)
class _TurnCandidate:
    index: int
    turn_id: str
    messages: tuple[Message, ...]
    chars: int
    pinned: bool


class ContextBudget:
    """Select complete prior turns under hard turn/character history limits."""

    def __init__(
        self,
        *,
        max_history_turns: int = 8,
        max_history_chars: int = 12000,
    ):
        if int(max_history_turns) < 0:
            raise ValueError("max_history_turns must be non-negative")
        if int(max_history_chars) < 0:
            raise ValueError("max_history_chars must be non-negative")
        self.max_history_turns = int(max_history_turns)
        self.max_history_chars = int(max_history_chars)

    def build(
        self,
        conversation: Conversation,
        current_user_message_id: str,
    ) -> ProviderContextWindow:
        current = conversation.get_message(str(current_user_message_id or ""))
        if current is None or current.role != "user":
            raise ValueError("Expected an existing current user message")

        current_turn_index = self._turn_index(conversation, current.turn_id)
        if current_turn_index is None:
            raise ValueError("Expected current user message to reference an existing turn")

        messages_by_id = {message.id: message for message in conversation.messages}
        candidates: list[_TurnCandidate] = []
        for index, turn in enumerate(conversation.turns[:current_turn_index]):
            eligible: list[Message] = []
            for message_id in turn.message_ids:
                message = messages_by_id.get(message_id)
                if self._eligible_history_message(message):
                    eligible.append(message)
            if not self._is_complete_history_turn(eligible):
                continue
            candidates.append(
                _TurnCandidate(
                    index=index,
                    turn_id=turn.id,
                    messages=tuple(eligible),
                    chars=sum(len(message.content) for message in eligible),
                    pinned=any(message.pinned for message in eligible),
                )
            )

        ranked = sorted(
            candidates,
            key=lambda candidate: (candidate.pinned, candidate.index),
            reverse=True,
        )
        selected: list[_TurnCandidate] = []
        history_chars = 0
        for candidate in ranked:
            if len(selected) >= self.max_history_turns:
                continue
            if history_chars + candidate.chars > self.max_history_chars:
                continue
            selected.append(candidate)
            history_chars += candidate.chars

        selected.sort(key=lambda candidate: candidate.index)
        provider_messages: list[dict[str, str]] = []
        included_turn_ids: list[str] = []
        included_message_ids: list[str] = []
        for candidate in selected:
            included_turn_ids.append(candidate.turn_id)
            for message in candidate.messages:
                provider_messages.append(
                    {"role": message.role, "content": message.content}
                )
                included_message_ids.append(message.id)

        provider_messages.append({"role": "user", "content": current.content})
        return ProviderContextWindow(
            messages=tuple(provider_messages),
            included_turn_ids=tuple(included_turn_ids),
            included_message_ids=tuple(included_message_ids),
            omitted_history_turns=len(candidates) - len(selected),
            history_chars=history_chars,
            history_turns=len(selected),
        )

    @staticmethod
    def _eligible_history_message(message: Message | None) -> bool:
        return bool(
            message is not None
            and message.role in {"user", "assistant"}
            and message.state is MessageState.COMPLETED
            and str(message.content or "")
        )

    @staticmethod
    def _is_complete_history_turn(messages: list[Message]) -> bool:
        roles = {message.role for message in messages}
        return "user" in roles and "assistant" in roles

    @staticmethod
    def _turn_index(conversation: Conversation, turn_id: str) -> int | None:
        for index, turn in enumerate(conversation.turns):
            if turn.id == turn_id:
                return index
        return None
