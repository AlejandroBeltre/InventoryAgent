"""Gettext catalogue tooling without GNU gettext (no msgfmt on the build machines).

The `.po` files are the source of truth (translators edit them); the `.mo` files are
committed so no build step needs `msgfmt`. `python -m tests.i18n_tools` recompiles every
`locale/*/LC_MESSAGES/django.po`; a test fails if a committed `.mo` is stale.
Supports what the catalogues use: msgid/msgstr, multi-line strings, \\n \\t \\" \\\\ escapes,
`#` comments and the header entry. No plural forms, no msgctxt (refused loudly).
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
LOCALE_DIR = BACKEND / "locale"
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


def _unquote(raw: str) -> str:
    raw = raw.strip()
    if not (raw.startswith('"') and raw.endswith('"')):
        raise ValueError(f"not a quoted string: {raw!r}")
    out: list[str] = []
    chars = iter(raw[1:-1])
    for ch in chars:
        if ch == "\\":
            nxt = next(chars)
            if nxt not in _ESCAPES:
                raise ValueError(f"unsupported escape \\{nxt}")
            out.append(_ESCAPES[nxt])
        else:
            out.append(ch)
    return "".join(out)


def parse_po(text: str) -> dict[str, str]:
    """{msgid: msgstr} including the header entry under the empty msgid."""
    entries: dict[str, str] = {}
    current: str | None = None
    ids: list[str] = []
    strs: list[str] = []

    def flush() -> None:
        nonlocal ids, strs
        if ids or strs:
            entries["".join(ids)] = "".join(strs)
        ids, strs = [], []

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("msgctxt", "msgid_plural", "msgstr[")):
            raise ValueError(f"unsupported entry: {line[:30]}")
        if line.startswith("msgid "):
            if current == "msgstr":
                flush()
            current = "msgid"
            ids.append(_unquote(line[6:]))
        elif line.startswith("msgstr "):
            current = "msgstr"
            strs.append(_unquote(line[7:]))
        elif line.startswith('"'):
            (ids if current == "msgid" else strs).append(_unquote(line))
        else:
            raise ValueError(f"cannot parse: {line[:40]}")
    flush()
    return entries


def compile_mo(entries: dict[str, str]) -> bytes:
    """The GNU .mo binary for `entries`, skipping untranslated (empty) messages."""
    items = sorted((k, v) for k, v in entries.items() if v or k == "")
    ids = b""
    strs = b""
    offsets: list[tuple[int, int, int, int]] = []
    for key, value in items:
        kb, vb = key.encode("utf-8"), value.encode("utf-8")
        offsets.append((len(ids), len(kb), len(strs), len(vb)))
        ids += kb + b"\0"
        strs += vb + b"\0"
    count = len(items)
    keystart = 7 * 4 + 16 * count
    valuestart = keystart + len(ids)
    table = b""
    for key_offset, key_len, _, _ in offsets:
        table += struct.pack("<II", key_len, keystart + key_offset)
    for _, _, value_offset, value_len in offsets:
        table += struct.pack("<II", value_len, valuestart + value_offset)
    header = struct.pack("<7I", 0x950412DE, 0, count, 7 * 4, 7 * 4 + 8 * count, 0, 0)
    return header + table + ids + strs


def compile_all() -> list[Path]:
    written: list[Path] = []
    for po in sorted(LOCALE_DIR.glob("*/LC_MESSAGES/django.po")):
        mo = po.with_suffix(".mo")
        mo.write_bytes(compile_mo(parse_po(po.read_text(encoding="utf-8"))))
        written.append(mo)
    return written


def quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return '"' + escaped + '"'


_PLACEHOLDER = re.compile(r"%\((\w+)\)[sd]")


def placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER.findall(text))


if __name__ == "__main__":
    for path in compile_all():
        print(f"compiled {path.relative_to(BACKEND)}")
