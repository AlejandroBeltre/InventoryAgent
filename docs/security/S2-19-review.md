# Security review: S2-19 JSON request body hardening (PR #28, branch task/S2-19-json-hardening)

Reviewer: security agent. Reviewed commits 2e746b2 and 325d074 against origin/main (0fadb96).
Method: read the diff, then attacked the parser directly and through the DRF test client in a scratch worktree (SQLite, Python 3.13.6, Django 5.2.20, DEBUG=1). The full suite on the branch passes (1378 passed, 29 skipped). Postgres was not needed: every NUL and surrogate probe is stopped by DRF serializers before the database.

## Verdict: BLOCKED (one Medium finding, F1; small fix)

The design is sound and the stated Done-when is met, but the tokenizer regex has a memory amplification of about 75x the body size that grows with the configurable cap (1.1 GB at the 16 MiB maximum). F1 must be fixed (one-line regex change, measured below) before merge. F2 to F4 are Low and should be fixed or explicitly accepted by the human. No High or Critical findings.

## Done-when checklist

| Item | Result |
|---|---|
| Project parser is the only DEFAULT_PARSER_CLASSES entry, no form or multipart | Met. form-urlencoded, text/plain and empty content type all give 415. |
| Size cap before reading | Met. Content-Length over the cap gives 413 with the stream never read (the test uses a stream that raises on read). Otherwise `read(cap+1)`. DATA_UPLOAD_MAX_MEMORY_SIZE equals the cap. |
| Iterative depth scan before json.loads | Met. `[` x 1 MiB: 0.4 ms. `{"a":` x 50000: 0.2 ms. |
| NaN, Infinity, 1e999, duplicates | Met. Also `1E400000000`, `-1e999`, `[1e999]`. Duplicate keys that differ only by escape (`"a"` vs `"\u0061"`) are caught because the hook sees decoded keys. |
| Strict UTF-8, BOM, charset | Met. BOM, invalid bytes, latin-1 and utf-16 charsets give 400 invalid_json. |
| Error mapping and shape | Met. Stable codes, `{code, detail}` through api_exception_handler, body never echoed (marker test passes). |
| Every APIView uses the parser | Met for what exists, with the gaps in F3. |
| Settings validated at startup | Met (section 6). |

## Findings

### F1 (Medium): regex memory amplification of about 75x the body, scaling with the cap

File: backend/accounts/parsers.py:38 (`_TOKEN`), used at line 66.

The string alternative `"[^"\\]*(?:\\.[^"\\]*)*"` makes Python's regex engine push backtracking state for every escape in a string. A body of one string full of escapes (`"` + `\n` x 500000 + `"`, valid or unterminated, unauthenticated, any JSON endpoint) costs this, measured with tracemalloc:

| Body size | Time | Peak memory (current regex) | Peak memory (possessive regex) |
|---|---|---|---|
| 1 MiB | 117 ms | 78 MB | 0 MB (18 ms) |
| 4 MiB | 376 ms | 299 MB | 0 MB (65 ms) |
| 16 MiB | 1689 ms | 1140 MB | 0 MB (243 ms) |

Through the login endpoint, a 1 MB escape string peaked at 66 MB. At the default cap this multiplies per concurrent request (gunicorn sync workers each hold it for about 100 ms), so a modest unauthenticated flood can push a small Railway container toward its memory limit. If the human raises JSON_BODY_MAX_BYTES toward the 16 MiB allowed maximum (for example for the later import endpoint), a single request needs over 1 GB. The size cap is therefore not the effective memory bound the PR claims ("the byte cap bounds them").

Required fix: make the string match possessive so no backtrack state is kept, for example `"[^"\\]*+(?:\\.[^"\\]*+)*+"|[\[\]{}"]` (measured: 8 ms, 0 MB at 1 MiB; 123 ms, 0 MB at 16 MiB; needs Python 3.11 or later, the project targets 3.12). Keep the unterminated-string behaviour (a lone `"` still falls to the second alternative and raises malformed). Add a test that scans a 1 MiB escape-heavy string under tracemalloc and asserts a peak below, say, 10 MB, and the same for an unterminated one.

### F2 (Low): oversized and malformed bodies are parsed before any throttle, so CPU can be burned unthrottled

File: backend/accounts/views.py:169 (LoginView), also lines 306, 339, 419, 460 and backend/accounts/mfa_views.py:129, 177, 236, 314 (the `request.data` access happens before `throttle.attempt`).

Measured through the test client after the login IP throttle had tripped (429 for valid-shape bodies): 40 hostile bodies still returned 400 (never 429), and a 1 MiB body of quote characters cost about 160 ms (0.5 s at the parser level under tracemalloc). Parsing is bounded and linear, so this is not a vulnerability by itself, but a single client can keep a worker busy with 1 MiB junk bodies indefinitely and the S2-01 limits never see it. Nothing is wrong about a parse error not counting as a login attempt; the concern is cost without any ceiling.

Required fix or decision: either accept and rely on a proxy rate limit (infra item I2), or call the IP throttle (`login_ip`, `reset_ip` and so on) before touching `request.data` for the unauthenticated endpoints. Do not count parse errors against the account throttle (an attacker could lock a victim out). The human decides; list the choice in the PR. After F1 is fixed the worst case drops to roughly 20 to 100 ms per MiB.

### F3 (Low): the "every view uses the parser" test can be bypassed by two DRF mechanisms

File: backend/tests/test_json_hardening.py:311-335.

The test inspects only the view class (`p.callback.cls`, `vars(view)`). DRF lets a view get a different parser through (a) `@action(parser_classes=[...])` on a ViewSet, and (b) `SomeView.as_view(parser_classes=[...])` in a URLconf. Both end up in `callback.initkwargs`, not on the class, so the test would pass while the view uses another parser (for example DRF's FormParser or MultiPartParser, or the unhardened JSONParser). This matters for the S2-03 catalog endpoints (PR #27), which are not covered yet. The test also does not flag a view that overrides `get_parsers()`.

Required fix: in the walk, also assert `not p.callback.initkwargs.get("parser_classes")` and that `"get_parsers" not in vars(view)` (and for ViewSets, check each action's initkwargs, which are in the router-generated patterns' `callback.initkwargs`). Also assert that the number of discovered views equals the number of URL patterns that resolve to a view, so a pattern the walk silently skips (a plain Django function view) fails the test. Re-run this test after S2-03 merges and when it does, confirm the catalog views are listed.

### F4 (Low): chunked uploads are read as an empty body, and the cap+1 read path is not reachable under the shipped server

File: backend/accounts/parsers.py:107-121; backend/Dockerfile:22 (gunicorn sync WSGI).

Django's WSGIRequest treats a missing or non-integer CONTENT_LENGTH as 0 and wraps wsgi.input in a limited stream, so a `Transfer-Encoding: chunked` or malformed-length request reaches the parser as an empty stream (DRF then sees no stream). Measured: Content-Length `abc`, `5, 5` and a 5000-digit length all give a normal validation 400 (empty body), and `-5` gives 400 invalid_json. No 5xx, no memory use, and the over-cap check on a declared length works. So the defence is safe, but the "reads at most cap+1 bytes" branch is effectively dead code in production and the chunked behaviour is a confusing "field required" error for a legitimate chunked client. The ASGI path (which would buffer the whole body before the view) is not used: only config/wsgi.py exists and the image runs gunicorn.

Required fix: none for safety. Document in the parser docstring and the PR that chunked bodies are treated as empty under WSGI, and that moving to ASGI would require a body limit at the server (Django's ASGI handler reads the full body before the view), so the proxy cap (I1) becomes mandatory then.

### F5 (Info): the 415 message echoes the request Content-Type

DRF's UnsupportedMediaType puts the client-supplied media type in `detail` (for example `Unsupported media type "text/plain" in request.`). This is a header, not the body, it is returned as JSON, and it is not a leak. Noted because the PR states that nothing from the request is echoed; the statement holds for the body only. No fix required.

## Adversarial results (item by item)

Item 1, can any body give a 500, hang or excessive resource use: no 5xx and no hang found. Everything below was run on the parser or the login endpoint. Only F1 shows excessive memory.

- `[` x 100000, `[` x 1 MiB, `{"a":` x 50000: json_too_deep in under 4 ms.
- 1 MiB of lone quotes or `""` pairs: 160 to 550 ms, linear, 1 MiB peak. 1 MiB of `[]` elements or `1,` elements or empty strings: 360 to 680 ms, up to 24 MB. 100k-key object: 300 ms, 22 MB. These are the legitimate-JSON worst cases and are acceptable.
- Catastrophic backtracking: none found. The regex is linear (only memory, F1). Long strings (1 MiB) 4 ms. Backslash floods 95 to 105 ms but 79 MB (F1).
- Integers: 5000 digits and 1 million digits give 400 invalid_json (Python's int digit limit raises ValueError, mapped). Float with 1 million digits parses in 14 ms. Exponent with a million digits is refused. `1e-999999` becomes 0.0 (accepted, harmless).
- Lone surrogate `\ud800`, NUL `\u0000`: the parser accepts them (valid JSON), DRF CharField and EmailField reject them in every existing serializer (login, reset, confirm checked), so no database encoding error (a 500 on Postgres) is reachable today. Every future serializer must use DRF fields that reject them, or the catalog import will need an explicit check: see later task L2.
- Lying, negative, non-numeric and multiple Content-Length: covered in F4, all 4xx or normal validation. A declared length over the cap gives 413 before any read.
- No code reads `request.body` before the parser: grep finds no `request.body` or `request.POST` use; DRF views are csrf_exempt so CsrfViewMiddleware does not read the body. The only non-DRF view is `/health` (GET, JsonResponse, no body).

Item 2, scanner versus json.loads: consistent. The scanner skips whole strings with escapes, counts every other bracket, and rejects negative depth and lone quotes. json.loads fails at the first invalid token, and any valid prefix has the same nesting as the scanner's count, so a body the scan passes cannot make json.loads descend deeper than the cap (the scan overcounts nothing and undercounts only on input json.loads rejects before descending). Brackets inside strings, `\"` and `\\` sequences, U+2028 and U+2029 inside strings, and mismatched `[}` (scan accepts, json refuses with invalid_json, 2000 bytes of `[}` repeated: 1.7 ms) behave correctly. A 2-million-case random fuzz of bracket, quote and backslash soup with depth 3 found 0 RecursionErrors. At the maximum depth 100 the parser works even with the recursion limit lowered to 150. The C accelerator is what runs on CPython; it uses its own recursion check and the cap is far below its limit.

Item 3, strictness: correct. Duplicate detection runs on decoded keys (so `"a"` and `"\u0061"` collide, tested), at all nesting levels. object_pairs_hook cost is linear. NaN, Infinity, -Infinity refused through parse_constant. Overflowing floats refused through parse_float. Big integers: ValueError mapped. `-0`, `1e-999999` pass (benign).

Item 4, errors and leaks: body never echoed (marker test, plus my own). 413 for size, 415 for wrong content type, 400 for the rest, identical `{code, detail}` shape on all five POST endpoints and the MFA views because all inherit TenantAPIView. There are no non-DRF views that read JSON. GET `/me/` with a nested body: the body is not parsed unless `request.data` is accessed, and the view does not access it, so a valid-token GET returns 200 (reasonable; the PR test covers no 5xx). Bad tokens give 401 before parsing, by design.

Item 5, interactions: see F2 (throttle). The cross-tenant harness client is unaffected: the full suite passes, and the strict parser only changes behaviour for hostile bodies. The all-views test: F3.

Item 6, settings validation: non-integer values raise RuntimeError at import; zero, negative, above the range all raise. `int()` tolerates surrounding whitespace, underscores and other Unicode digits (`" 5 "`, `"1_000"`): harmless. Validation runs regardless of DEBUG. DATA_UPLOAD_MAX_MEMORY_SIZE is set equal to the cap (it does not itself limit streamed reads; the parser does).

Item 7, i18n: four new msgids are present in both catalogues with Spanish translations. I compared each .mo with its .po: identical sets (the only difference is the `\n` escape in one existing message, a parsing artefact of my script, not of the files).

Item 8, merge of main: the diff of the branch against origin/main adds exactly four msgids per catalogue (33 to 37) and removes nothing, so no msgids were lost on either side. The compiled .mo files carry all 36 non-header entries, matching the .po. Minor: a doubled blank line before the first new entry in both .po files (cosmetic).

## Human and infra items (not for the builder)

- I1 (infra, human): set a request body limit at or below JSON_BODY_MAX_BYTES at the Railway edge or reverse proxy, and note it in the runbook. It becomes mandatory if the app moves to ASGI (F4).
- I2 (infra, human): a per-IP request rate limit at the edge covers F2 for unauthenticated endpoints, if the human does not want the in-app change.
- I3 (human): confirm the default caps (1 MiB, depth 32) and the duplicate-key refusal (chosen to match S2-01). They are proposals, not SOW decisions.
- I4 (human, with infra): production values of JSON_BODY_MAX_BYTES and JSON_MAX_DEPTH, if overridden. With F1 fixed, memory at 16 MiB is bounded by the parsed structure (about 25x for flat arrays of empty containers), which should be sized before raising the cap.

## Later tasks

- L1: the catalog import (S2-03 and following) may need a larger per-view body cap. That requires a reviewed per-view parser subclass; F3's test must then allow exactly that class by name, not a general override.
- L2: any serializer that accepts free text (catalog names, notes) must use DRF CharField (rejects NUL and lone surrogates) so neither can reach Postgres. Add a harness check when S2-03 merges.
- L3: after S2-03 (PR #27) merges, re-run the all-views test against the catalog URLs and add them to the hostile-body test matrix.

## Re-review

Fix F1 (required) and F3 (recommended), decide F2, then ask for a re-review. F1 should take one regex edit plus a memory test.

---

# Re-review (head b3cb920: F1, F3, F4 fixes plus merge of main with the S2-03 catalog API)

## Verdict: APPROVED (F1 closed; F2 stays a human decision; two Low advisories below do not block)

Method: scratch worktree of origin/task/S2-19-json-hardening at b3cb920, Python 3.13.6 locally, SQLite. Full suite: 1640 passed, 28 skipped (includes the S2-02 MFA tests, S2-01 auth tests and the catalog tests). tests/test_json_hardening.py alone: 169 passed. Postgres not run (Docker not needed; the changes are parser-only and the builder reports 1664 passed on Postgres in CI).

## F1 closed (regex memory amplification)

Possessive regex at backend/accounts/parsers.py:47. My earlier escape-heavy bodies, tracemalloc peak and time:

| Body | 1 MiB | 4 MiB | 16 MiB |
|---|---|---|---|
| escape-heavy valid string | 0.0 MB, 8 ms | 0.0 MB, 29 ms | 0.0 MB, 120 ms |
| escape-heavy unterminated | 0.0 MB, 8 ms | 0.0 MB, 30 ms | 0.0 MB, 128 ms |
| backslash pairs | 0.0 MB, 8 ms | 0.0 MB, 30 ms | 0.0 MB, 117 ms |
| `\u0041` escapes | 0.0 MB, 8 ms | 0.0 MB, 28 ms | 0.0 MB, 109 ms |
| trailing lone backslash | 0.0 MB, 4 ms | 0.0 MB, 13 ms | 0.0 MB, 50 ms |
| backslashes with no quote | 0.0 MB, 13 ms | 0.0 MB, 52 ms | 0.0 MB, 243 ms |

Before the fix the first row was 78, 299 and 1140 MB. All linear. Through the real parser with the cap raised to 16 MiB: escape-heavy 16 MiB body 213 ms.

Semantics identical to the old tokenizer: the token streams (every matched string, bracket and lone quote) of old and new regex were compared on 1,000,000 random strings drawn from quotes, backslashes, brackets, `\"`, `\\`, `\u0041`, U+2028, NUL and letters (0 differences), and exhaustively on every string of length 0 to 8 over the alphabet `"`, `\`, `a`, `[`, `]` (0 differences). The builder's 20000-case scan-versus-json.loads fuzz also passes. Depth behaviour is therefore unchanged from the first review. Possessive quantifiers need Python 3.11 or later: pyproject has requires-python >=3.12, CI uses 3.12 (backend.yml) and the Dockerfile is python:3.12-slim. Supported.

## F3 closed, with two contrived gaps (Low, advisory)

parser_violations now checks class parser_classes, `vars(cls)`, callback.initkwargs, get_parsers overrides in the MRO, per-action `@action(parser_classes)` and any non-DRF callback, and the test requires the items, locations and login routes to be listed (catalog routes are covered). I tried to slip views past it with these mechanisms, all flagged: mixin supplying parser_classes, class property parser_classes, `@api_view` + `@parser_classes`, router-generated extra action with parser_classes, `as_view({...}, parser_classes=...)` actions mapping, view inside an included namespaced URLconf, lambda, functools.partial, csrf_exempt wrapped view. (A plain `@api_view` function is also flagged because `api_view` always sets parser_classes on its wrapper class: a conservative false positive, fine.)

Not flagged, both require someone to write explicit bypass code and neither exists in the repo:
- A1 (Low): a view that overrides `initialize_request` or `dispatch` to assign `request.parsers = [...]`. Suggested hardening: also refuse overrides of `initialize_request`, `dispatch` and `get_parsers` below APIView in the MRO, or let the PR template's security checklist cover it.
- A2 (Low): a non-DRF function view is allowed by `__name__ == "health"` (test line 312), so a plain function named `health` registered at any URL would pass. Suggested hardening: allow-list by the exact callable (`core.health.health`) rather than by name.

## F4 closed

Chunked and malformed-length behaviour documented in the parser docstring.

## Catalog and regression checks

- The catalog hostile-body matrix (POST, PUT, PATCH, 16 reproducers on items, suppliers and supplier-parts, plus nested query and hostile GET body on the list routes) passes: no 5xx.
- S2-01 login, refresh, reset and S2-02 MFA endpoints (all use `request.data`) pass unchanged in the full run.

## Advisory on caps (for the human, with F2)

F2 (CPU before throttle) is unchanged and remains the human decision listed in the PR. With memory fixed, the remaining cost is CPU per token: 1 MiB of `""` pairs costs about 0.3 s through the real parser at the default cap, and 16 MiB costs about 5.4 s. So if the human raises JSON_BODY_MAX_BYTES above a few MiB (for example for the catalog import), the per-request CPU grows linearly and the edge rate limit and body limit (I1, I2 in the first review) become more important. Memory is no longer a constraint on the cap. Per-view caps for the import remain a later, separately reviewed task (L1 to L3 unchanged).

No new dependencies. No findings block merge.
