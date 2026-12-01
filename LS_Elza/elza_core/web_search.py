"""Canonical provider-neutral web-search profile for Elza Core."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any
from urllib.parse import urlparse

from .errors import CoreError, ErrorCategory
from .model import SourceRef
from .tools.contracts import SideEffectLevel, ToolSpec


WEB_SEARCH_TOOL_ID = "web_search"


class WebSearchFreshness(str, Enum):
    NONE = "none"
    CURRENT = "current"
    RECENT = "recent"
    DATE_RANGE = "date_range"


def _scope_error(detail: str) -> CoreError:
    return CoreError(
        code="invalid_web_search_scope",
        category=ErrorCategory.INVALID_REQUEST,
        user_message="Invalid web search scope",
        retryable=False,
        diagnostic=detail,
    )


def _result_error(detail: str) -> CoreError:
    return CoreError(
        code="invalid_web_search_result",
        category=ErrorCategory.TOOL_ERROR,
        user_message="Invalid web search result",
        retryable=False,
        diagnostic=detail,
    )


def _validated_domain(raw_domain: str) -> str:
    domain = raw_domain.strip()
    if not domain or any(character.isspace() for character in domain):
        raise _scope_error(f"invalid allowed domain: {raw_domain!r}")
    if "://" in domain or any(character in domain for character in "/?#@"):
        raise _scope_error(f"allowed domain must be host-only: {domain!r}")

    try:
        parsed = urlparse(f"//{domain}")
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise _scope_error(f"invalid allowed domain {domain!r}: {exc}") from exc

    if (
        not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or port is not None
        or parsed.netloc != domain
    ):
        raise _scope_error(f"allowed domain must be a host without path or credentials: {domain!r}")
    return domain


@dataclass(frozen=True)
class WebSearchRequest:
    query: str
    freshness: WebSearchFreshness
    allowed_domains: tuple[str, ...]
    max_results: int
    language: str = ""
    date_from: str = ""
    date_to: str = ""

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "WebSearchRequest":
        if not isinstance(data, Mapping):
            raise _scope_error(f"request_type={type(data).__name__}")

        query_value = data.get("query")
        if not isinstance(query_value, str) or not query_value.strip():
            raise _scope_error("query must be a non-empty string")
        query = query_value.strip()

        freshness_value = data.get("freshness")
        try:
            freshness = WebSearchFreshness(freshness_value)
        except (TypeError, ValueError) as exc:
            raise _scope_error(f"invalid freshness: {freshness_value!r}") from exc

        raw_domains = data.get("allowed_domains")
        if not isinstance(raw_domains, (list, tuple)):
            raise _scope_error("allowed_domains must be an array")
        domains: list[str] = []
        seen_domains: set[str] = set()
        for raw_domain in raw_domains:
            if not isinstance(raw_domain, str) or not raw_domain.strip():
                raise _scope_error("allowed_domains contains a blank or non-string value")
            domain = _validated_domain(raw_domain)
            domain_key = domain.casefold()
            if domain_key in seen_domains:
                raise _scope_error(f"duplicate allowed domain: {domain}")
            seen_domains.add(domain_key)
            domains.append(domain)

        max_results = data.get("max_results")
        if isinstance(max_results, bool) or not isinstance(max_results, int):
            raise _scope_error("max_results must be an integer")
        if not 1 <= max_results <= 20:
            raise _scope_error(f"max_results out of range: {max_results}")

        raw_language = data.get("language", "")
        if not isinstance(raw_language, str):
            raise _scope_error("language must be a string")
        language = raw_language.strip()

        raw_date_from = data.get("date_from", "")
        raw_date_to = data.get("date_to", "")
        if not isinstance(raw_date_from, str) or not isinstance(raw_date_to, str):
            raise _scope_error("date range values must be strings")
        date_from = raw_date_from.strip()
        date_to = raw_date_to.strip()

        if freshness is WebSearchFreshness.DATE_RANGE:
            if not date_from or not date_to:
                raise _scope_error("date_range requires date_from and date_to")
            try:
                parsed_from = date.fromisoformat(date_from)
                parsed_to = date.fromisoformat(date_to)
            except ValueError as exc:
                raise _scope_error(f"invalid ISO date: {exc}") from exc
            if parsed_from > parsed_to:
                raise _scope_error("date_from must not be later than date_to")
        elif date_from or date_to:
            raise _scope_error("date_from/date_to are valid only for date_range freshness")

        return cls(
            query=query,
            freshness=freshness,
            allowed_domains=tuple(domains),
            max_results=max_results,
            language=language,
            date_from=date_from,
            date_to=date_to,
        )

    def to_arguments(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "query": self.query,
            "freshness": self.freshness.value,
            "allowed_domains": list(self.allowed_domains),
            "max_results": self.max_results,
        }
        if self.language:
            result["language"] = self.language
        if self.date_from:
            result["date_from"] = self.date_from
        if self.date_to:
            result["date_to"] = self.date_to
        return result


def web_search_tool_spec() -> ToolSpec:
    return ToolSpec(
        id=WEB_SEARCH_TOOL_ID,
        description="Search fresh web information",
        side_effect=SideEffectLevel.READ,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": "string", "minLength": 1},
                "freshness": {
                    "type": "string",
                    "enum": [item.value for item in WebSearchFreshness],
                },
                "allowed_domains": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "uniqueItems": True,
                },
                "language": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 20},
                "date_from": {"type": "string", "format": "date"},
                "date_to": {"type": "string", "format": "date"},
            },
            "required": ["query", "freshness", "allowed_domains", "max_results"],
        },
    )


@dataclass(frozen=True)
class ParsedWebSearchResult:
    output: dict[str, Any]
    sources: tuple[SourceRef, ...]


def parse_web_search_result(output: Any) -> ParsedWebSearchResult:
    try:
        if not isinstance(output, Mapping):
            raise _result_error(f"result_type={type(output).__name__}")
        raw_results = output.get("results")
        if not isinstance(raw_results, list):
            raise _result_error(f"results_type={type(raw_results).__name__}")

        canonical_results: list[dict[str, Any]] = []
        sources: list[SourceRef] = []
        source_keys: set[tuple[str, str]] = set()

        for index, raw_item in enumerate(raw_results):
            if not isinstance(raw_item, Mapping):
                raise _result_error(f"result[{index}] type={type(raw_item).__name__}")

            source_id = raw_item.get("source_id")
            title = raw_item.get("title")
            url = raw_item.get("url")
            if not isinstance(source_id, str) or not source_id.strip():
                raise _result_error(f"result[{index}] invalid source_id={source_id!r}")
            if not isinstance(title, str) or not title.strip():
                raise _result_error(f"result[{index}] invalid title={title!r}")
            if not isinstance(url, str) or not url.strip():
                raise _result_error(f"result[{index}] invalid url={url!r}")

            source_id = source_id.strip()
            title = title.strip()
            url = url.strip()
            parsed_url = urlparse(url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                raise _result_error(f"result[{index}] invalid absolute web url={url!r}")

            snippet = raw_item.get("snippet", "")
            published_at = raw_item.get("published_at", "")
            retrieved_at = raw_item.get("retrieved_at", "")
            metadata = raw_item.get("metadata", {})
            if not isinstance(snippet, str):
                raise _result_error(f"result[{index}] snippet_type={type(snippet).__name__}")
            if not isinstance(published_at, str):
                raise _result_error(f"result[{index}] published_at_type={type(published_at).__name__}")
            if not isinstance(retrieved_at, str):
                raise _result_error(f"result[{index}] retrieved_at_type={type(retrieved_at).__name__}")
            if not isinstance(metadata, Mapping):
                raise _result_error(f"result[{index}] metadata_type={type(metadata).__name__}")

            item: dict[str, Any] = {
                "source_id": source_id,
                "title": title,
                "url": url,
            }
            if snippet:
                item["snippet"] = snippet
            if published_at:
                item["published_at"] = published_at
            if retrieved_at:
                item["retrieved_at"] = retrieved_at
            if metadata:
                item["metadata"] = dict(metadata)
            canonical_results.append(item)

            key = (source_id, "web")
            if key in source_keys:
                continue
            source_keys.add(key)
            source_metadata = dict(metadata)
            source_metadata["url"] = url
            if published_at:
                source_metadata["published_at"] = published_at
            if retrieved_at:
                source_metadata["retrieved_at"] = retrieved_at
            sources.append(
                SourceRef(
                    id=source_id,
                    kind="web",
                    label=title,
                    detail=snippet,
                    metadata=source_metadata,
                )
            )

        canonical_output = dict(output)
        canonical_output["results"] = canonical_results
        try:
            json.dumps(canonical_output, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise _result_error(
                f"Search result is not JSON-serializable: {type(exc).__name__}: {exc}"
            ) from exc

        return ParsedWebSearchResult(
            output=canonical_output,
            sources=tuple(sources),
        )
    except CoreError:
        raise
    except Exception as exc:
        raise _result_error(f"{type(exc).__name__}: {exc}") from exc
