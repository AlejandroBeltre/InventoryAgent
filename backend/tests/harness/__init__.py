"""Cross-tenant test harness (S1-06). See tests/harness/README in `registry.py`.

How a later task covers its endpoints: add an `Endpoint(...)` to
`tests/harness/endpoints.py` (one per named route, list and detail separately).
The enumeration test fails CI until every routed URL is registered or allowlisted.
"""
