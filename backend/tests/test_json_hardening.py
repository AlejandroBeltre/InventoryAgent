"""S2-19: JSON request body hardening. Finding P1: '[' * 100000 gave an unauthenticated 500."""

from __future__ import annotations

import io
import json
import random
import time
from typing import Any

import pytest
from accounts.parsers import BodyTooLarge, JsonTooDeep, StrictJSONParser, check_depth
from django.conf import settings
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from imports.parsers import ImportFileParser
from rest_framework.exceptions import ParseError
from rest_framework.test import APIClient
from rest_framework.views import APIView

from tests.auth_helpers import bearer, login
from tests.harness.world import World
from tests.test_auth_settings_and_i18n import PROD, settings_run

pytestmark = pytest.mark.django_db

CAP: int = settings.JSON_BODY_MAX_BYTES
DEPTH: int = settings.JSON_MAX_DEPTH
JSON = "application/json"
POST_ENDPOINTS = [
    "login",
    "token-logout",
    "password-change",
    "password-reset",
    "password-reset-confirm",
]
POST_URLS = {
    "login": "accounts:login",
    "token-logout": "accounts:logout",
    "password-change": "accounts:password-change",
    "password-reset": "accounts:password-reset",
    "password-reset-confirm": "accounts:password-reset-confirm",
}


AUTHENTICATED = {"token-logout", "password-change"}


def client_for(name: str) -> APIClient:
    """Anonymous where the endpoint allows it; a real bearer client where it needs one."""
    if name not in AUTHENTICATED:
        return APIClient()
    return bearer(login("buyer-a@example.com").json()["access_token"])


def _raw(client: APIClient) -> Any:
    """generic() takes bytes at runtime; the stubs say str."""
    return client


def send(client: APIClient, name: str, body: bytes, content_type: str = JSON) -> Any:
    return _raw(client).generic("POST", reverse(POST_URLS[name]), body, content_type=content_type)


def assert_clean(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.content[:200]
    body = response.json()
    assert body["code"] == code
    assert isinstance(body["detail"], str) and body["detail"]


REPRODUCERS: list[tuple[str, bytes, int, str]] = [
    ("deep array", b"[" * 100000, 400, "json_too_deep"),
    ("deep object", b'{"a":' * 50000, 400, "json_too_deep"),
    ("depth cap + 1", b"[" * (DEPTH + 1) + b"]" * (DEPTH + 1), 400, "json_too_deep"),
    ("invalid utf-8", b'{"email": "\xff\xfe"}', 400, "invalid_json"),
    ("bom", b'\xef\xbb\xbf{"a": 1}', 400, "invalid_json"),
    ("nan", b'{"a": NaN}', 400, "invalid_json"),
    ("infinity", b'{"a": Infinity}', 400, "invalid_json"),
    ("minus infinity", b'{"a": -Infinity}', 400, "invalid_json"),
    ("overflow float", b'{"a": 1e999}', 400, "invalid_json"),
    ("duplicate keys", b'{"email": "a@b.co", "email": "c@d.co"}', 400, "invalid_json"),
    ("empty-ish", b"   ", 400, "invalid_json"),
    ("truncated", b'{"a": ', 400, "invalid_json"),
    ("unterminated string", b'{"a": "x', 400, "malformed"),
    ("stray close", b"]]", 400, "malformed"),
    ("huge int", b'{"a": ' + b"9" * 20000 + b"}", 400, "invalid_json"),
    ("too large", b'{"a": "' + b"x" * (CAP + 10) + b'"}', 413, "body_too_large"),
]


@pytest.mark.parametrize("name", POST_ENDPOINTS)
@pytest.mark.parametrize(("label", "body", "status", "code"), REPRODUCERS)
def test_hostile_bodies_are_4xx_with_a_stable_code_and_fast(
    world: World, name: str, label: str, body: bytes, status: int, code: str
) -> None:
    client = client_for(name)
    started = time.monotonic()
    response = send(client, name, body)
    assert time.monotonic() - started < 5, label
    assert_clean(response, status, code)


def test_a_50_mb_body_is_refused_before_it_is_read() -> None:
    body = b'{"a": "' + b"x" * (50 * 1024 * 1024) + b'"}'
    started = time.monotonic()
    response = send(APIClient(), "login", body)
    assert time.monotonic() - started < 5
    assert_clean(response, 413, "body_too_large")


@pytest.mark.parametrize("name", POST_ENDPOINTS)
def test_wrong_content_type_and_charset(world: World, name: str) -> None:
    client = client_for(name)
    assert send(client, name, b"a=b", "application/x-www-form-urlencoded").status_code == 415
    assert send(client, name, b"{}", "text/plain").status_code == 415
    assert (
        send(client, name, b'{"a": 1}', "multipart/form-data; boundary=x").status_code == 415
    )  # no form parser reachable
    bad_charset = send(client, name, b"{}", "application/json; charset=latin-1")
    assert_clean(bad_charset, 400, "invalid_json")


def test_empty_body_reaches_validation_not_a_500() -> None:
    response = send(APIClient(), "login", b"")
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_body_just_under_and_over_the_size_cap() -> None:
    prefix = b'{"email": "'
    suffix = b'", "password": "x"}'
    under = prefix + b"a" * (CAP - len(prefix) - len(suffix)) + suffix
    over = under + b" "
    assert len(under) == CAP and len(over) == CAP + 1
    assert send(APIClient(), "login", under).status_code == 400  # parsed; fails validation
    assert send(APIClient(), "login", under).json()["code"] == "invalid_request"
    assert_clean(send(APIClient(), "login", over), 413, "body_too_large")


def test_just_under_and_over_the_depth_cap() -> None:
    ok = b"[" * DEPTH + b"]" * DEPTH
    # a list is parsed (then rejected by the serializer as not an object), never a depth error
    assert send(APIClient(), "login", ok).json()["code"] == "invalid_request"
    nested_obj = b'{"a":' * (DEPTH - 1) + b"{}" + b"}" * (DEPTH - 1)
    assert send(APIClient(), "login", nested_obj).json()["code"] == "invalid_request"


def test_nesting_inside_strings_does_not_count() -> None:
    body = json.dumps(
        {"email": "[" * 100000 + "{" * 1000, "password": '\\"' + "[" * 5000 + '"}{'}
    ).encode()
    assert len(body) < CAP
    assert send(APIClient(), "login", body).json()["code"] == "invalid_request"


@pytest.mark.parametrize(
    "text",
    [
        '["\\\\", "' + "[" * 200 + '"]',  # escaped backslash then quote closes the string
        '["\\"' + "[" * 200 + '"]',  # escaped quote keeps the string open
        '{"k\\"[[[[[[": "\\\\\\"[[[["}',
        '"' + "\\\\" * 1000 + '"',
    ],
)
def test_escape_state_is_tracked(text: str) -> None:
    json.loads(text)  # sanity: valid JSON whatever its brackets look like
    check_depth(text, 2)  # must not raise: the brackets are inside strings


def test_escape_edge_that_closes_a_string_counts_depth_after_it() -> None:
    text = '["\\\\"' + "[" * 40 + "]"  # string is a lone backslash; then 40 real brackets
    with pytest.raises(JsonTooDeep):
        check_depth(text, 32)


def test_chunked_body_over_the_cap_is_refused_while_reading() -> None:
    class Req:
        META: dict[str, str] = {}  # no Content-Length: a chunked upload

    stream = io.BytesIO(b'["' + b"x" * (CAP + 5) + b'"]')
    with pytest.raises(BodyTooLarge):
        StrictJSONParser().parse(stream, JSON, {"request": Req()})
    assert stream.tell() == CAP + 1  # never read past the cap plus one byte


def test_declared_length_over_the_cap_is_refused_before_reading() -> None:
    class Req:
        META = {"CONTENT_LENGTH": str(CAP + 1)}

    class Boom(io.BytesIO):
        def read(self, *args: Any) -> bytes:
            raise AssertionError("body was read")

    with pytest.raises(BodyTooLarge):
        StrictJSONParser().parse(Boom(b"[]"), JSON, {"request": Req()})


def test_valid_json_still_works(world: World) -> None:
    response = login("buyer-a@example.com")
    assert response.status_code == 200
    me = bearer(response.json()["access_token"]).get(reverse("accounts:me"))
    assert me.status_code == 200


def test_get_with_a_hostile_body_is_not_a_500(world: World) -> None:
    access = login("buyer-a@example.com").json()["access_token"]
    client = bearer(access)
    response = _raw(client).generic("GET", reverse("accounts:me"), b"[" * 100000, content_type=JSON)
    assert response.status_code < 500
    anonymous = _raw(APIClient()).generic(
        "GET", reverse("accounts:me"), b"[" * 100000, content_type=JSON
    )
    assert anonymous.status_code in (401, 403)


def test_the_parse_error_body_is_localised() -> None:
    es = _raw(APIClient()).generic(
        "POST",
        reverse("accounts:login"),
        b"[" * 1000,
        content_type=JSON,
        HTTP_ACCEPT_LANGUAGE="es",
    )
    en = _raw(APIClient()).generic(
        "POST",
        reverse("accounts:login"),
        b"[" * 1000,
        content_type=JSON,
        HTTP_ACCEPT_LANGUAGE="en",
    )
    assert es.json()["code"] == en.json()["code"] == "json_too_deep"
    assert es.json()["detail"] != en.json()["detail"]


# ---- fuzz -------------------------------------------------------------------------------------


def _random_structure(rng: random.Random, depth: int) -> str:
    if depth <= 0 or rng.random() < 0.2:
        return rng.choice(['"s"', "1", "-1.5e3", "null", "true", '"\\\\"', '"\\""', '"[{"'])
    if rng.random() < 0.5:
        items = ",".join(_random_structure(rng, depth - 1) for _ in range(rng.randint(0, 3)))
        return f"[{items}]"
    pairs = ",".join(
        f'"k{i}":{_random_structure(rng, depth - 1)}' for i in range(rng.randint(0, 3))
    )
    return "{" + pairs + "}"


def test_fuzz_random_bytes_and_structures_never_5xx() -> None:
    rng = random.Random(1234)  # noqa: S311 - test data
    client = APIClient()
    bodies: list[bytes] = [rng.randbytes(rng.randint(0, 400)) for _ in range(150)]
    alphabet = b'[]{}",:\\ 0-.eEntul'
    bodies += [bytes(rng.choice(alphabet) for _ in range(rng.randint(1, 300))) for _ in range(150)]
    bodies += [_random_structure(rng, rng.randint(1, 9)).encode() for _ in range(150)]
    for body in bodies:
        response = send(client, "login", body)
        assert response.status_code < 500, body[:80]
        assert "code" in response.json()


def test_fuzz_parser_directly_raises_only_parse_errors() -> None:
    from rest_framework.exceptions import ParseError

    rng = random.Random(99)  # noqa: S311 - test data
    parser = StrictJSONParser()
    for _ in range(500):
        body = _random_structure(rng, rng.randint(1, 9)).encode() + b"[" * rng.randint(0, 80)
        if rng.random() < 0.5:
            cut = rng.randint(0, len(body))
            body = body[:cut] + rng.randbytes(rng.randint(0, 5)) + body[cut:]
        try:
            parser.parse(io.BytesIO(body), JSON, {"request": None})
        except ParseError:
            pass


# ---- configuration ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"JSON_BODY_MAX_BYTES": "0"}, "JSON_BODY_MAX_BYTES must be an integer"),
        ({"JSON_BODY_MAX_BYTES": "-5"}, "JSON_BODY_MAX_BYTES must be an integer"),
        ({"JSON_BODY_MAX_BYTES": "99999999999"}, "JSON_BODY_MAX_BYTES must be an integer"),
        ({"JSON_BODY_MAX_BYTES": "abc"}, "must be integers"),
        ({"JSON_MAX_DEPTH": "0"}, "JSON_MAX_DEPTH must be an integer"),
        ({"JSON_MAX_DEPTH": "100000"}, "JSON_MAX_DEPTH must be an integer"),
        ({"JSON_MAX_DEPTH": "1.5"}, "must be integers"),
    ],
)
def test_bad_limits_stop_startup_with_debug_off(override: dict[str, str], reason: str) -> None:
    out = settings_run({**PROD, **override}, "1")
    assert out.returncode != 0
    assert reason in out.stderr


def test_good_limits_and_django_cap_consistency() -> None:
    out = settings_run(
        {**PROD, "JSON_BODY_MAX_BYTES": "2048", "JSON_MAX_DEPTH": "8"},
        "s.JSON_BODY_MAX_BYTES, s.DATA_UPLOAD_MAX_MEMORY_SIZE, s.JSON_MAX_DEPTH",
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["2048", "2048", "8"]
    assert settings.DATA_UPLOAD_MAX_MEMORY_SIZE == settings.JSON_BODY_MAX_BYTES


# ---- every view uses the project parser -------------------------------------------------------


NON_DRF_ALLOWED = {"health"}  # GET only, reads no body


# S2-05 (S2-19 review, L1): the one view that takes a file instead of JSON, by name, with the one
# parser it may use. Its limits are tested in tests/test_import_api.py.
NAMED_PARSERS: dict[str, list[Any]] = {"imports.views.ImportViewSet": [ImportFileParser]}


def parser_violations(patterns: list[Any], prefix: str = "") -> tuple[list[str], list[str]]:
    """(listed views, violations). Looks past the class: initkwargs, actions, get_parsers."""
    listed: list[str] = []
    bad: list[str] = []
    for p in patterns:
        if isinstance(p, URLResolver):
            sub_listed, sub_bad = parser_violations(p.url_patterns, prefix + str(p.pattern))
            listed += sub_listed
            bad += sub_bad
            continue
        assert isinstance(p, URLPattern)
        route = prefix + str(p.pattern)
        cls = getattr(p.callback, "cls", None)
        if cls is None or not issubclass(cls, APIView):
            if getattr(p.callback, "__name__", "") not in NON_DRF_ALLOWED:
                bad.append(f"{route}: not a DRF view")
            continue
        listed.append(route)
        named = NAMED_PARSERS.get(f"{cls.__module__}.{cls.__qualname__}")
        if cls.parser_classes != (named or [StrictJSONParser]):
            bad.append(f"{route}: parser_classes differ")
        if "parser_classes" in vars(cls) and named is None:
            bad.append(f"{route}: class overrides parser_classes")
        if getattr(p.callback, "initkwargs", {}).get("parser_classes"):
            bad.append(f"{route}: as_view/initkwargs parser_classes")
        for klass in cls.__mro__:
            if (
                klass is not APIView
                and "get_parsers" in vars(klass)
                and klass.__module__ != ("rest_framework.views")
            ):
                bad.append(f"{route}: overrides get_parsers")
                break
        for name in dir(cls):
            method = getattr(cls, name, None)
            if callable(method) and "parser_classes" in getattr(method, "kwargs", {}):
                bad.append(f"{route}: action {name} sets parser_classes")
    return listed, bad


def test_every_drf_view_uses_the_project_parser_and_none_overrides_it() -> None:
    assert settings.REST_FRAMEWORK["DEFAULT_PARSER_CLASSES"] == [
        "accounts.parsers.StrictJSONParser"
    ]
    listed, bad = parser_violations(get_resolver().url_patterns)
    assert bad == []
    assert len(listed) >= 7
    assert any("items" in r for r in listed) and any("locations" in r for r in listed)
    assert any("login" in r for r in listed)


def test_the_parser_meta_check_catches_views_that_slip_past_a_class_check() -> None:
    from django.http import HttpResponse
    from django.urls import path
    from rest_framework.decorators import action
    from rest_framework.parsers import JSONParser
    from rest_framework.response import Response
    from rest_framework.viewsets import ViewSet

    class Plain(APIView):
        pass

    class ClassOverride(APIView):
        parser_classes = [JSONParser]

    class GetParsers(APIView):
        def get_parsers(self) -> list[Any]:
            return [JSONParser()]

    class WithAction(ViewSet):
        @action(detail=False, methods=["post"], parser_classes=[JSONParser])
        def upload(self, request: Any) -> Response:
            return Response()

    def plain_function(request: Any) -> HttpResponse:
        return HttpResponse()

    assert parser_violations([path("ok", Plain.as_view())])[1] == []
    bad_cases = {
        "class": path("a", ClassOverride.as_view()),
        "initkwargs": path("b", Plain.as_view(parser_classes=[JSONParser])),
        "get_parsers": path("c", GetParsers.as_view()),
        "action": path("d", WithAction.as_view({"post": "upload"})),
        "function": path("e", plain_function),
    }
    for label, pattern in bad_cases.items():
        assert parser_violations([pattern])[1], label


# ---- memory and time stay bounded (S2-19 F1) --------------------------------------------------


def _peak(text: str) -> tuple[int, float]:
    import tracemalloc

    tracemalloc.start()
    started = time.monotonic()
    try:
        check_depth(text, DEPTH)
    except ParseError:
        pass
    elapsed = time.monotonic() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak, elapsed


@pytest.mark.parametrize(
    "text",
    [
        '"' + "\\n" * 500_000 + '"',  # escape-heavy string, valid
        '"' + "\\n" * 500_000,  # escape-heavy, unterminated
        '"' + "\\\\" * 500_000 + '"',
        "[]" * 500_000,  # many small tokens
        '""' * 500_000,
        '"a",' * 200_000,
    ],
)
def test_the_depth_scan_has_bounded_memory_and_time(text: str) -> None:
    body = len(text.encode())
    assert body <= 1_100_000
    peak, elapsed = _peak(text)
    assert peak < 4 * body, peak
    assert elapsed < 3, elapsed


def test_scan_agrees_with_json_loads_on_small_fuzz() -> None:
    rng = random.Random(7)  # noqa: S311 - test data
    for _ in range(20000):
        text = "".join(rng.choice('[]{}"\\a,: ') for _ in range(rng.randint(0, 14)))
        try:
            check_depth(text, 3)
            scan_ok = True
        except ParseError:
            scan_ok = False
        try:
            json.loads(text)
        except (ValueError, RecursionError):
            continue
        # Valid JSON: the scan may refuse only when it really nests deeper than 3.
        if not scan_ok:
            assert text.count("[") + text.count("{") > 3, text


def test_error_bodies_never_echo_the_request() -> None:
    marker = b"SECRET-MARKER-12345"
    for body in (
        b'{"a": "' + marker + b'", "a": 1}',
        b'{"p": "' + marker + b'" NaN',
        b"[" * 100 + b'"' + marker,
        b"\xff" + marker,
    ):
        assert marker not in send(APIClient(), "login", body).content


# ---- catalog endpoints (S2-03) ----------------------------------------------------------------

CATALOG_LISTS = ["catalog:item-list", "catalog:supplier-list", "catalog:supplierpart-list"]


@pytest.mark.parametrize("route", CATALOG_LISTS)
@pytest.mark.parametrize(("label", "body", "status", "code"), REPRODUCERS)
def test_catalog_writes_refuse_hostile_bodies(
    world: World, route: str, label: str, body: bytes, status: int, code: str
) -> None:
    client = bearer(login("buyer-a@example.com").json()["access_token"])
    url = reverse(route)
    started = time.monotonic()
    created = _raw(client).generic("POST", url, body, content_type=JSON)
    assert_clean(created, status, code)
    assert time.monotonic() - started < 5, label
    for method in ("PUT", "PATCH"):
        detail = _raw(client).generic(
            method,
            reverse(route.replace("-list", "-detail"), args=[999999]),
            body,
            content_type=JSON,
        )
        assert detail.status_code < 500, (method, label)
        assert detail.status_code in (400, 404, 413), (method, label, detail.status_code)


def test_catalog_lists_with_hostile_queries_and_bodies_are_not_5xx(world: World) -> None:
    client = bearer(login("buyer-a@example.com").json()["access_token"])
    for route in [*CATALOG_LISTS, "catalog:location-list"]:
        url = reverse(route)
        assert client.get(url).status_code == 200
        assert client.get(url + "?a[b][c]=" + "[" * 2000).status_code < 500
        hostile = _raw(client).generic("GET", url, b"[" * 100000, content_type=JSON)
        assert hostile.status_code < 500
