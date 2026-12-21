"""The project's only request-body parser: strict, size-capped and depth-capped JSON (S2-19).

Why: DRF's JSONParser catches only ValueError, so a body like "[" * 100000 reached
json.loads, raised RecursionError and became an unauthenticated 500 on every JSON endpoint.
This parser never hands json.loads a body it has not measured first:

1. Size. A Content-Length over JSON_BODY_MAX_BYTES is refused (413) before one byte is read;
   without a trustworthy length (chunked) at most cap + 1 bytes are read and a longer body is
   refused (413).
2. UTF-8, strictly. Invalid bytes, a BOM and any other declared charset are refused.
3. Depth. An iterative scan (a regex tokenizer that skips whole strings, escapes included,
   plus a counter; no recursion) refuses nesting deeper than JSON_MAX_DEPTH before json.loads.
4. Strict values. NaN, Infinity, numbers that overflow to infinity and DUPLICATE KEYS are
   refused (documented choice, same rules as the S2-01 token JSON: a duplicate key is an
   attack or a bug, and last-one-wins would silently pick one).

Every failure is a ParseError subclass with a stable `code`, rendered as {"code","detail"} by
accounts.errors.api_exception_handler: invalid_json, malformed, json_too_deep (400) and
body_too_large (413). The response never echoes any part of the body.

Deployment notes. Under gunicorn WSGI (the shipped server) Django treats a chunked or
malformed-length request as an empty body, so the "read at most cap + 1 bytes" branch is
effectively unreachable there (safe: an empty body reaches validation). Moving to ASGI would
require a body limit at the server or proxy, because Django's ASGI handler buffers the whole
body before the view runs.

Not done on purpose:
caps on keys per object or array length; the byte cap already bounds them (about 500k
elements at the default), and the cap is the control that matters.
"""

from __future__ import annotations

import json
import re
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.parsers import BaseParser

# A whole string (escapes included; possessive quantifiers keep no backtracking state, so
# memory stays constant and time linear, S2-19 F1) or one structural
# character. A lone quote means an unterminated string.
_TOKEN = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"|[\[\]{}"]', re.DOTALL)
_CHARSET = re.compile(r"charset\s*=\s*\"?([^\s;\"]+)", re.IGNORECASE)


class InvalidJson(ParseError):
    default_detail = _("The request body is not valid JSON.")
    default_code = "invalid_json"


class MalformedJson(ParseError):
    default_detail = _("The request body is malformed.")
    default_code = "malformed"


class JsonTooDeep(ParseError):
    default_detail = _("The request body is nested too deeply.")
    default_code = "json_too_deep"


class BodyTooLarge(ParseError):
    status_code = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
    default_detail = _("The request body is too large.")
    default_code = "body_too_large"


def check_depth(text: str, max_depth: int) -> None:
    """Refuse nesting deeper than max_depth. Iterative: cannot recurse whatever the input."""
    depth = 0
    for match in _TOKEN.finditer(text):
        piece = match.group()
        if piece in ("[", "{"):
            depth += 1
            if depth > max_depth:
                raise JsonTooDeep()
        elif piece in ("]", "}"):
            depth -= 1
            if depth < 0:
                raise MalformedJson()
        elif piece == '"':  # a quote that starts no complete string
            raise MalformedJson()


def _refuse_constant(_name: str) -> Any:
    raise ValueError("NaN and Infinity are not allowed")


def _parse_float(raw: str) -> float:
    value = float(raw)
    if value in (float("inf"), float("-inf")):
        raise ValueError("number out of range")
    return value


def _refuse_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


class StrictJSONParser(BaseParser):
    media_type = "application/json"

    def parse(self, stream: Any, media_type: str | None = None, parser_context: Any = None) -> Any:
        max_bytes = int(settings.JSON_BODY_MAX_BYTES)
        max_depth = int(settings.JSON_MAX_DEPTH)
        request = (parser_context or {}).get("request")
        declared = getattr(request, "META", {}).get("CONTENT_LENGTH")
        try:
            if declared not in (None, "") and int(declared) > max_bytes:
                raise BodyTooLarge()
        except ValueError:
            pass  # unparseable length: fall through to the bounded read below
        charset = _CHARSET.search(media_type or "")
        if charset and charset.group(1).lower().replace("_", "-") not in ("utf-8", "utf8"):
            raise InvalidJson()
        try:
            raw = stream.read(max_bytes + 1)
        except (OSError, ValueError) as exc:
            raise MalformedJson() from exc
        if len(raw) > max_bytes:
            raise BodyTooLarge()
        try:
            text = raw.decode("utf-8")
        except UnicodeError as exc:
            raise InvalidJson() from exc
        check_depth(text, max_depth)  # json.loads only ever sees a body that passed this
        try:
            return json.loads(
                text,
                object_pairs_hook=_refuse_duplicates,
                parse_constant=_refuse_constant,
                parse_float=_parse_float,
            )
        except RecursionError as exc:  # unreachable after the scan; kept as a hard backstop
            raise JsonTooDeep() from exc
        except (ValueError, OverflowError, UnicodeError) as exc:  # JSONDecodeError is a ValueError
            raise InvalidJson() from exc
