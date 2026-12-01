"""Host-neutral Contract-v2 attachment resolution and vision validation."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Protocol

from .async_operations import AsyncCancellationToken
from .contract_v2 import AttachmentV2, CoreRequestV2
from .errors import CoreError, ErrorCategory
from .providers.base import ProviderCapabilities


DEFAULT_IMAGE_MIME_TYPES = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
    }
)


@dataclass(frozen=True)
class AttachmentPolicyV2:
    allowed_mime_types: frozenset[str] = DEFAULT_IMAGE_MIME_TYPES
    max_items: int = 4
    max_item_bytes: int = 20 * 1024 * 1024
    max_total_bytes: int = 32 * 1024 * 1024


@dataclass(frozen=True)
class ResolvedAttachmentV2:
    id: str
    kind: str
    mime_type: str
    content: bytes
    metadata: dict[str, Any] = field(default_factory=dict)


class AttachmentResolverV2(Protocol):
    async def resolve(
        self,
        attachment: AttachmentV2,
        cancel_token: AsyncCancellationToken,
    ) -> ResolvedAttachmentV2: ...


class V2AttachmentRuntime:
    """Resolve declared image attachments to validated provider-neutral bytes."""

    def __init__(
        self,
        *,
        resolver: AttachmentResolverV2 | None = None,
        policy: AttachmentPolicyV2 | None = None,
    ) -> None:
        self.resolver = resolver
        self.policy = policy or AttachmentPolicyV2()

    async def prepare(
        self,
        request: CoreRequestV2,
        *,
        provider_capabilities: ProviderCapabilities,
        cancel_token: AsyncCancellationToken,
    ) -> tuple[dict[str, Any], ...]:
        return await self.prepare_declarations(
            tuple(request.attachments),
            provider_capabilities=provider_capabilities,
            cancel_token=cancel_token,
        )

    async def prepare_declarations(
        self,
        attachments: tuple[AttachmentV2, ...],
        *,
        provider_capabilities: ProviderCapabilities,
        cancel_token: AsyncCancellationToken,
    ) -> tuple[dict[str, Any], ...]:
        if not attachments:
            return ()

        self._validate_declarations(attachments)
        if not provider_capabilities.vision:
            raise CoreError(
                code="provider_vision_unsupported",
                category=ErrorCategory.PROVIDER_ERROR,
                user_message="The selected provider cannot process image attachments",
                retryable=False,
            )
        if self.resolver is None:
            raise CoreError(
                code="attachment_resolver_required",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Image attachment content is not available to Core",
                retryable=False,
            )

        prepared: list[dict[str, Any]] = []
        for declaration in attachments:
            self._raise_if_cancelled(cancel_token)
            try:
                resolved = await self.resolver.resolve(declaration, cancel_token)
            except CoreError:
                raise
            except Exception as exc:
                raise CoreError(
                    code="attachment_resolution_error",
                    category=ErrorCategory.INVALID_REQUEST,
                    user_message="Image attachment content could not be resolved",
                    retryable=False,
                    diagnostic=f"attachment_id={declaration.id}; {type(exc).__name__}: {exc}",
                ) from exc
            self._raise_if_cancelled(cancel_token)
            prepared.append(self._validate_resolved(declaration, resolved))
        return tuple(prepared)

    def _validate_declarations(self, attachments: tuple[AttachmentV2, ...]) -> None:
        policy = self.policy
        if len(attachments) > policy.max_items:
            raise CoreError(
                code="attachment_count_exceeded",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Too many image attachments",
                retryable=False,
            )

        total = 0
        seen_ids: set[str] = set()
        for attachment in attachments:
            if attachment.id in seen_ids:
                raise CoreError(
                    code="duplicate_attachment_id",
                    category=ErrorCategory.INVALID_REQUEST,
                    user_message="Request contains duplicate attachment identifiers",
                    retryable=False,
                )
            seen_ids.add(attachment.id)
            if attachment.kind != "image" or attachment.mime_type not in policy.allowed_mime_types:
                raise CoreError(
                    code="attachment_type_unsupported",
                    category=ErrorCategory.INVALID_REQUEST,
                    user_message="Attachment type is not supported for vision input",
                    retryable=False,
                )
            if attachment.size_bytes <= 0 or attachment.size_bytes > policy.max_item_bytes:
                raise CoreError(
                    code="attachment_size_invalid",
                    category=ErrorCategory.INVALID_REQUEST,
                    user_message="Image attachment size is outside policy",
                    retryable=False,
                )
            total += attachment.size_bytes
        if total > policy.max_total_bytes:
            raise CoreError(
                code="attachment_total_exceeded",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Image attachment total exceeds policy",
                retryable=False,
            )

    @staticmethod
    def _validate_resolved(
        declaration: AttachmentV2,
        resolved: ResolvedAttachmentV2,
    ) -> dict[str, Any]:
        if not isinstance(resolved, ResolvedAttachmentV2):
            raise CoreError(
                code="attachment_resolution_invalid",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Image attachment resolver returned an invalid result",
                retryable=False,
                diagnostic=f"attachment_id={declaration.id}; result_type={type(resolved).__name__}",
            )
        content = resolved.content
        if not isinstance(content, bytes):
            raise CoreError(
                code="attachment_resolution_invalid",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Image attachment resolver returned invalid content",
                retryable=False,
                diagnostic=f"attachment_id={declaration.id}; content_type={type(content).__name__}",
            )
        if (
            resolved.id != declaration.id
            or resolved.kind != declaration.kind
            or resolved.mime_type != declaration.mime_type
            or len(content) != declaration.size_bytes
        ):
            raise CoreError(
                code="attachment_resolution_mismatch",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Resolved image attachment does not match its declaration",
                retryable=False,
                diagnostic=(
                    f"declared={declaration.id}/{declaration.kind}/{declaration.mime_type}/{declaration.size_bytes}; "
                    f"resolved={resolved.id}/{resolved.kind}/{resolved.mime_type}/{len(content)}"
                ),
            )

        metadata = copy.deepcopy(declaration.metadata)
        metadata.update(copy.deepcopy(resolved.metadata))
        return {
            "id": declaration.id,
            "kind": declaration.kind,
            "mime_type": declaration.mime_type,
            "size_bytes": declaration.size_bytes,
            "content": content,
            "metadata": metadata,
        }

    @staticmethod
    def _raise_if_cancelled(cancel_token: AsyncCancellationToken) -> None:
        if cancel_token.cancelled:
            raise CoreError(
                code="operation_cancelled",
                category=ErrorCategory.CANCELLED,
                user_message="Operation was cancelled",
                retryable=False,
            )
