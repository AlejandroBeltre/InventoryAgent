"""Enumerate every routed URL pattern, including DRF router output and includes.

What enumeration cannot see (tripwires cover some, review covers the rest): paths
answered by middleware before URL resolution, ASGI/WSGI mounts wrapping Django,
`request.urlconf` swaps (a test bans `urlconf` use in production code), and patterns
appended after the resolver cache is built. Any middleware that returns a response
without calling get_response needs its own cross-tenant test (PR checklist item).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from django.urls import URLPattern, URLResolver, get_resolver


@dataclass(frozen=True)
class Route:
    route: str  # full pattern text, e.g. "widgets/<int:pk>/"
    name: str | None  # fully namespaced url name, or None if the pattern is unnamed
    callback: Callable[..., Any]


def _walk(
    patterns: Sequence[URLPattern | URLResolver], route_prefix: str, ns_prefix: str
) -> Iterator[Route]:
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            ns = f"{ns_prefix}{pattern.namespace}:" if pattern.namespace else ns_prefix
            yield from _walk(pattern.url_patterns, route_prefix + str(pattern.pattern), ns)
        elif isinstance(pattern, URLPattern):
            name = f"{ns_prefix}{pattern.name}" if pattern.name else None
            yield Route(route_prefix + str(pattern.pattern), name, pattern.callback)
        else:  # pragma: no cover - Django only yields the two types above
            raise TypeError(f"Unknown URL entry {pattern!r}")


def enumerate_routes(urlconf: str | None = None) -> list[Route]:
    """Every leaf pattern of `urlconf` (default: settings.ROOT_URLCONF)."""
    return list(_walk(get_resolver(urlconf).url_patterns, "", ""))
