"""The boundary with a client's ERP (FR-H1): `schema.py` has the records that cross it,
`interface.py` what a connector does, and `requisitions.py` turns an approved order into a draft.

No connector ships in the MVP, and nothing calls this package yet. The rest of the application must
not import it, so that it does not depend on any ERP (tests/test_connectors.py checks that).

A new connector passes the contract in tests/connector_contract.py.
"""
