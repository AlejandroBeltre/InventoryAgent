"""`python -m core.export_openapi` (run from backend/): validate the schema and rewrite
backend/openapi.yaml. Fails, writing nothing, if drf-spectacular reports any warning.

`--stdout` prints the YAML instead of writing the file (used by the determinism test).
"""

from __future__ import annotations

import argparse
import os

STDOUT_FD = 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.export_openapi")
    parser.add_argument("--stdout", action="store_true", help="print instead of writing")
    args = parser.parse_args(argv)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ.setdefault("DJANGO_DEBUG", "1")
    import django

    django.setup()
    from drf_spectacular.validation import validate_schema

    from core.openapi import SCHEMA_FILE, build_schema, render_schema

    validate_schema(build_schema())
    data = render_schema().encode("utf-8")
    if args.stdout:
        view = memoryview(data)
        while view:  # raw bytes: no newline translation on Windows; os.write may be partial
            view = view[os.write(STDOUT_FD, view) :]
        return 0
    SCHEMA_FILE.write_bytes(data)
    print(f"wrote {SCHEMA_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
