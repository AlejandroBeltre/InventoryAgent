"""S2-21 security review F1 and F4: the catalogue tool refuses what msgfmt --check refuses and
never compiles a blank translation."""

from __future__ import annotations

import gettext
import io

import pytest

from tests.i18n_tools import (
    LOCALE_DIR,
    PoError,
    compile_mo,
    is_translated,
    parse_po,
    placeholder_problems,
)

HEADER = 'msgid ""\nmsgstr ""\n"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'


def po(body: str, header: str = HEADER) -> str:
    return header + body


def catalogue(entries: dict[str, str]) -> gettext.GNUTranslations:
    return gettext.GNUTranslations(io.BytesIO(compile_mo(entries)))


# ---- F1: an untranslated plural is not a blank translation -------------------------------


def test_an_all_empty_plural_is_untranslated_and_is_not_compiled() -> None:
    entries = parse_po(po('msgid "bag"\nmsgid_plural "bags"\nmsgstr[0] ""\nmsgstr[1] ""\n'))
    assert entries["bag\0bags"] == "" and not is_translated(entries["bag\0bags"])
    # not in the compiled catalogue: ngettext falls back to the English msgid, never to ""
    translations = catalogue(entries)
    assert translations.ngettext("bag", "bags", 1) == "bag"
    assert translations.ngettext("bag", "bags", 2) == "bags"


@pytest.mark.parametrize("first", ["", "bolsa"])
def test_a_partly_empty_plural_is_refused_loudly(first: str) -> None:
    second = "" if first else "bolsas"
    with pytest.raises(PoError, match="some forms empty"):
        parse_po(
            po(f'msgid "bag"\nmsgid_plural "bags"\nmsgstr[0] "{first}"\nmsgstr[1] "{second}"\n')
        )


def test_compile_refuses_a_value_with_an_empty_form_even_if_built_by_hand() -> None:
    with pytest.raises(PoError, match="blank translation"):
        compile_mo({"": "", "bag\0bags": "bolsa\0"})


def test_is_translated_checks_every_form() -> None:
    assert is_translated("a") and is_translated("a\0b")
    assert not is_translated("") and not is_translated(None)
    assert not is_translated("a\0") and not is_translated("\0b") and not is_translated("\0")


def test_a_translated_plural_selects_the_right_form() -> None:
    entries = parse_po(
        po('msgid "bag"\nmsgid_plural "bags"\nmsgstr[0] "bolsa"\nmsgstr[1] "bolsas"\n')
    )
    translations = catalogue(entries)
    assert [translations.ngettext("bag", "bags", n) for n in (0, 1, 2, 1000)] == [
        "bolsas",
        "bolsa",
        "bolsas",
        "bolsas",
    ]


# ---- F4 ------------------------------------------------------------------------------------


def test_the_number_of_forms_must_match_nplurals() -> None:
    three = 'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "x"\nmsgstr[1] "y"\nmsgstr[2] "z"\n'
    with pytest.raises(PoError, match="nplurals=2"):
        parse_po(po(three))
    with pytest.raises(PoError, match="nplurals=3"):
        parse_po(
            po(
                'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "x"\nmsgstr[1] "y"\n',
                HEADER.replace("nplurals=2", "nplurals=3"),
            )
        )
    one = 'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "x"\n'
    with pytest.raises(PoError, match="msgstr\\[0\\] and msgstr\\[1\\]"):
        parse_po(po(one))


def test_plural_entries_need_a_plural_forms_header() -> None:
    body = 'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "x"\nmsgstr[1] "y"\n'
    with pytest.raises(PoError, match="Plural-Forms"):
        parse_po(po(body, 'msgid ""\nmsgstr ""\n"Language: es\\n"\n\n'))


def test_placeholders_are_checked_per_form() -> None:
    entries = parse_po(
        po(
            'msgid "%(n)d bag"\nmsgid_plural "%(n)d bags"\n'
            'msgstr[0] "%(n)d bolsa"\nmsgstr[1] "bolsas"\n'
            'msgid "Hi %(name)s"\nmsgstr "Hola %(nombre)s"\n'
        )
    )
    assert placeholder_problems(entries) == ["'%(n)d bag' form 1", "'Hi %(name)s' form 0"]
    good = parse_po(
        po(
            'msgid "%(n)d bag"\nmsgid_plural "%(n)d bags"\n'
            'msgstr[0] "una bolsa"\nmsgstr[1] "%(n)d bolsas"\n'
        )
    )
    assert placeholder_problems(good) == []  # a singular may leave the number out


def test_fuzzy_entries_are_skipped_like_msgfmt_does() -> None:
    entries = parse_po(
        po(
            '#, fuzzy\nmsgid "Save"\nmsgstr "Guardar?"\n\n'
            '#, python-format, fuzzy\nmsgid "bag"\nmsgid_plural "bags"\n'
            'msgstr[0] "bolsa?"\nmsgstr[1] "bolsas?"\n\n'
            'msgid "Open"\nmsgstr "Abrir"\n'
        )
    )
    assert entries["Save"] == "" and entries["bag\0bags"] == "" and entries["Open"] == "Abrir"
    translations = catalogue(entries)
    assert translations.gettext("Save") == "Save" and translations.gettext("Open") == "Abrir"


def test_a_fuzzy_flag_belongs_to_the_next_entry_only() -> None:
    entries = parse_po(
        po('msgid "A"\nmsgstr "a"\n\n#, fuzzy\nmsgid "B"\nmsgstr "b"\n\nmsgid "C"\nmsgstr "c"\n')
    )
    assert (entries["A"], entries["B"], entries["C"]) == ("a", "", "c")


def test_duplicate_msgids_are_refused() -> None:
    with pytest.raises(PoError, match="duplicate msgid"):
        parse_po(po('msgid "A"\nmsgstr "a"\n\nmsgid "A"\nmsgstr "b"\n'))
    with pytest.raises(PoError, match="duplicate msgid"):
        parse_po(
            po(
                'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "x"\nmsgstr[1] "y"\n\n'
                'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "x"\nmsgstr[1] "y"\n'
            )
        )


def test_an_entry_without_msgstr_is_refused_not_merged_into_the_next() -> None:
    with pytest.raises(PoError, match="without msgstr"):
        parse_po(po('msgid "a"\nmsgid_plural "b"\n\nmsgid "next"\nmsgstr "siguiente"\n'))
    with pytest.raises(PoError, match="without msgstr"):
        parse_po(po('msgid "a"\n\nmsgid "next"\nmsgstr "siguiente"\n'))
    with pytest.raises(PoError, match="without msgstr"):
        parse_po(po('msgid "a"\nmsgid_plural "b"\n'))


def test_msgstr_index_on_a_singular_entry_and_out_of_order_forms_are_refused() -> None:
    with pytest.raises(PoError, match="in order"):
        parse_po(po('msgid "a"\nmsgid_plural "b"\nmsgstr[1] "y"\nmsgstr[0] "x"\n'))
    with pytest.raises(PoError, match="singular entry"):
        parse_po(po('msgid "a"\nmsgstr[0] "x"\n'))


# ---- the committed catalogues -------------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "es"])
def test_the_committed_catalogues_pass_every_check(lang: str) -> None:
    entries = parse_po((LOCALE_DIR / lang / "LC_MESSAGES" / "django.po").read_text("utf-8"))
    assert placeholder_problems(entries) == []
    assert [k for k, v in entries.items() if k and not is_translated(v)] == []
    plurals = [k for k in entries if "\0" in k]
    assert len(plurals) == 19
