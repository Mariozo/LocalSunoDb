"""Host-neutral request-scoped user preference policy for Contract v2."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contract_v2 import CoreRequestV2
from .errors import CoreError, ErrorCategory


USER_PREFERENCES_KIND = "user_preferences"


@dataclass(frozen=True)
class TimestampPreferenceV2:
    enabled: bool
    format: str = ""

    def to_directive(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "format": self.format}


@dataclass(frozen=True)
class UserPreferencesV2:
    source_id: str = ""
    language: str | None = None
    concise: bool | None = None
    timestamp: TimestampPreferenceV2 | None = None

    def provider_instructions(self, request_language: str) -> str:
        """Render only non-deterministic preferences for the provider.

        The current request language has higher priority than a stored language
        preference. Deterministic output directives such as timestamps are
        intentionally excluded from provider instructions.
        """

        lines: list[str] = []
        if self.language is not None:
            lines.append(f"Response language: {request_language}.")
        if self.concise is True:
            lines.append("Keep the answer concise.")
        return "\n".join(lines)

    def output_directives(self) -> dict[str, Any]:
        """Return deterministic directives for host post-processing."""

        if self.timestamp is None:
            return {}
        return {"timestamp": self.timestamp.to_directive()}


def resolve_user_preferences(request: CoreRequestV2) -> UserPreferencesV2:
    """Resolve at most one canonical ``user_preferences`` context item."""

    if not isinstance(request, CoreRequestV2):
        raise TypeError("User preference policy requires CoreRequestV2")

    items = tuple(
        item for item in request.context_snapshot if item.kind == USER_PREFERENCES_KIND
    )
    if not items:
        return UserPreferencesV2()
    if len(items) != 1:
        raise _invalid("context_snapshot must contain at most one user_preferences item")

    item = items[0]
    data = item.data

    language: str | None = None
    if "language" in data:
        raw_language = data["language"]
        if not isinstance(raw_language, str) or len(raw_language.strip()) < 2:
            raise _invalid("language must be a non-empty language string")
        language = raw_language.strip()

    concise: bool | None = None
    if "concise" in data:
        raw_concise = data["concise"]
        if type(raw_concise) is not bool:
            raise _invalid("concise must be a boolean")
        concise = raw_concise

    timestamp: TimestampPreferenceV2 | None = None
    if "timestamp" in data:
        raw_timestamp = data["timestamp"]
        if not isinstance(raw_timestamp, dict):
            raise _invalid("timestamp must be an object")
        if "enabled" not in raw_timestamp or type(raw_timestamp["enabled"]) is not bool:
            raise _invalid("timestamp.enabled must be a boolean")

        enabled = raw_timestamp["enabled"]
        raw_format = raw_timestamp.get("format", "")
        if not isinstance(raw_format, str):
            raise _invalid("timestamp.format must be a string")
        if enabled and not raw_format.strip():
            raise _invalid("timestamp.format must be non-empty when timestamp is enabled")
        timestamp = TimestampPreferenceV2(enabled=enabled, format=raw_format)

    return UserPreferencesV2(
        source_id=item.id,
        language=language,
        concise=concise,
        timestamp=timestamp,
    )


def _invalid(detail: str) -> CoreError:
    return CoreError(
        code="user_preferences_invalid",
        category=ErrorCategory.INVALID_REQUEST,
        user_message="User preferences are invalid",
        retryable=False,
        diagnostic=detail,
    )
