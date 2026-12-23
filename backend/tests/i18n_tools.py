"""Gettext catalogue tooling without GNU gettext (no msgfmt on the build machines).

The `.po` files are the source of truth (translators edit them); the `.mo` files are
committed so no build step needs `msgfmt`. `python -m tests.i18n_tools` recompiles every
`locale/*/LC_MESSAGES/django.po`; a test fails if a committed `.mo` is stale.
Supports what the catalogues use: msgid/msgstr, plural entries (msgid_plural, msgstr[N]),
multi-line strings, \\n \\t \\" \\\\ escapes, `#` comments and the header entry. No msgctxt
(refused loudly).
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


class PoError(ValueError):
    """The catalogue is malformed. Raised loudly, like `msgfmt --check`."""


_NPLURALS = re.compile(r"nplurals\s*=\s*(\d+)")


def parse_po(text: str) -> dict[str, str]:
    """{msgid: msgstr} including the header entry under the empty msgid.

    A plural entry (msgid, msgid_plural, msgstr[0], msgstr[1]) is stored the way the .mo format
    stores it: the key is "singular\\0plural" and the value "form0\\0form1".

    Refused with PoError (as `msgfmt --check` does): a duplicate msgid, an entry without any
    msgstr (it would otherwise merge into the next msgid), a plural entry whose number of forms
    differs from `nplurals` in the header (or a plural entry with no Plural-Forms header), and
    a plural entry with SOME but not all forms empty.

    An untranslated entry has the value "": a singular with an empty msgstr, a plural whose
    forms are all empty, and a `#, fuzzy` entry (skipped, like msgfmt does, so it is neither
    compiled nor counted as translated). `compile_mo` leaves every "" value out.
    """
    entries: dict[str, str] = {}
    current: str | None = None
    ids: list[str] = []
    plural_ids: list[str] = []
    strs: list[list[str]] = []
    pending_fuzzy = False
    fuzzy = False
    indexed = False

    def flush() -> None:
        nonlocal ids, plural_ids, strs, fuzzy, indexed
        if ids or plural_ids or strs:
            key = "".join(ids)
            if plural_ids:
                key += "\0" + "".join(plural_ids)
            if not strs:
                raise PoError(f"entry without msgstr: {key!r}")
            if key in entries:
                raise PoError(f"duplicate msgid: {key!r}")
            forms = ["".join(form) for form in strs]
            if plural_ids and len(forms) < 2:
                raise PoError(f"plural entry needs msgstr[0] and msgstr[1]: {key!r}")
            if not plural_ids and (len(forms) != 1 or indexed):
                raise PoError(f"msgstr[N] on a singular entry: {key!r}")
            if plural_ids and any(forms) and not all(forms):
                raise PoError(f"plural entry with some forms empty: {key!r}")
            skipped = fuzzy and key != ""
            entries[key] = "" if skipped or not any(forms) else "\0".join(forms)
        ids, plural_ids, strs, fuzzy, indexed = [], [], [], False, False

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.startswith("#,") and "fuzzy" in [f.strip() for f in line[2:].split(",")]:
                pending_fuzzy = True
            continue
        if line.startswith("msgctxt"):
            raise PoError(f"unsupported entry: {line[:30]}")
        if line.startswith("msgid_plural "):
            current = "msgid_plural"
            plural_ids.append(_unquote(line[13:]))
        elif line.startswith("msgid "):
            flush()
            fuzzy, pending_fuzzy = pending_fuzzy, False
            current = "msgid"
            ids.append(_unquote(line[6:]))
        elif line.startswith("msgstr["):
            match = re.fullmatch(r"msgstr\[(\d+)\] (.*)", line)
            if match is None or int(match.group(1)) != len(strs):
                raise PoError(f"plural forms must be in order: {line[:30]}")
            current = "msgstr[]"
            indexed = True
            strs.append([_unquote(match.group(2))])
        elif line.startswith("msgstr "):
            current = "msgstr"
            strs.append([_unquote(line[7:])])
        elif line.startswith('"'):
            if current == "msgid":
                ids.append(_unquote(line))
            elif current == "msgid_plural":
                plural_ids.append(_unquote(line))
            elif strs:
                strs[-1].append(_unquote(line))
            else:
                raise PoError(f"string continuation without a keyword: {line[:30]}")
        else:
            raise PoError(f"cannot parse: {line[:40]}")
    flush()
    _check_plural_counts(entries)
    return entries


def _check_plural_counts(entries: dict[str, str]) -> None:
    plurals = [k for k, v in entries.items() if "\0" in k and v]
    if not plurals:
        return
    match = _NPLURALS.search(entries.get("", ""))
    if match is None:
        raise PoError("plural entries need a Plural-Forms header with nplurals")
    nplurals = int(match.group(1))
    for key in plurals:
        forms = entries[key].split("\0")
        if len(forms) != nplurals:
            raise PoError(f"{key!r} has {len(forms)} forms, the header says nplurals={nplurals}")


def entry_forms(value: str) -> list[str]:
    """The translated forms of one catalogue value (one for a singular entry)."""
    return value.split("\0")


def is_translated(value: str | None) -> bool:
    """True when the value exists and EVERY form of it is non-empty."""
    return bool(value) and all(entry_forms(value or ""))


def compile_mo(entries: dict[str, str]) -> bytes:
    """The GNU .mo binary for `entries`, leaving out untranslated (empty) messages."""
    for key, value in entries.items():
        if value and not all(entry_forms(value)):
            raise PoError(f"a form of {key!r} is empty; refusing to compile a blank translation")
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


def placeholder_problems(entries: dict[str, str]) -> list[str]:
    """Entries where a translated form has other placeholders than its message id.

    Checked PER FORM (a placeholder missing from one plural form is a defect even when another
    form has it). A singular entry must match its msgid. In a plural entry form 0 (the singular
    form in English and Spanish) may leave a placeholder out ("una bolsa") but may not add one;
    every other form must have exactly the placeholders of the msgid_plural.
    """
    problems: list[str] = []
    for key, value in entries.items():
        if not key or not value:
            continue
        singular, _, plural = key.partition("\0")
        for index, form in enumerate(entry_forms(value)):
            found = placeholders(form)
            if not plural:
                bad = found != placeholders(singular)
            elif index == 0:
                bad = not found <= placeholders(singular) | placeholders(plural)
            else:
                bad = found != placeholders(plural)
            if bad:
                problems.append(f"{singular!r} form {index}")
    return problems


if __name__ == "__main__":
    for path in compile_all():
        print(f"compiled {path.relative_to(BACKEND)}")
