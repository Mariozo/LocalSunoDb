"""Host-neutral persistence contracts for Elza Core Memory v1."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from .memory import MemoryItem

if TYPE_CHECKING:
    from .memory_write_policy import MemoryMutationPlan


class MemoryStore(Protocol):
    """Supply long-term-memory candidates for exact opaque host scopes."""

    async def list_items(self, scopes: tuple[str, ...]) -> tuple[MemoryItem, ...]: ...


class WritableMemoryStore(MemoryStore, Protocol):
    """Persist one Core-authorized Memory v1 mutation atomically."""

    async def apply_mutation(self, plan: MemoryMutationPlan) -> None: ...
