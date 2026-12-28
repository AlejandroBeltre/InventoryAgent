"""Draw the PDF of an approved order (FR-F7), in the active language.

`render` reads only its argument, so what is printed is decided in documents.py: the frozen contents
of the order, never the catalog of today. The same argument gives the same bytes.

Text that people typed is escaped, because reportlab reads its own markup in a paragraph. A
character that the font does not have is printed as its code, [U+4E2D], never left out.

The time grows faster than the number of lines: 500 take about a second, 2,000 about eight. Some
4,000 are the most that fit in the 30 seconds that a web request has by default.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from catalog.units import UNITS, pack_label
from django.utils import formats
from django.utils.translation import gettext as _
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .formats import number_text

FONTS = Path(__file__).parent / "fonts"
REGULAR, BOLD = "Roboto", "Roboto-Bold"
# From docs/design/tokens.json.
INK, MUTED, RULE, SHADE = (HexColor(c) for c in ("#121722", "#475163", "#D3D7DF", "#EBEDF2"))
FRAME_PADDING = 6  # points, which reportlab adds inside the margins
MARGIN = 16 * mm
LEFT = MARGIN + FRAME_PADDING
WIDTH = LETTER[0] - 2 * LEFT


@dataclass(frozen=True)
class PrintedLine:
    sku: str
    name: str
    stock_unit: str
    pack_size: Decimal
    pack_unit: str
    quantity: Decimal  # in stock units
    unit_cost: Decimal
    amount: Decimal


@dataclass(frozen=True)
class PrintedOrder:
    number: int
    buyer: str
    supplier: str
    currency: str | None
    approved_at: datetime
    content_hash: str
    # Both null until the order is marked as ordered.
    order_reference: str | None
    placed_at: datetime | None
    created_at: datetime  # of the document
    lines: Sequence[PrintedLine]

    @property
    def total(self) -> Decimal:
        return sum((line.amount for line in self.lines), Decimal(0))


def render(order: PrintedOrder) -> bytes:
    _load_fonts()
    _content, pages = _build(order, None)
    content, _pages = _build(order, pages)
    return content


def _build(order: PrintedOrder, pages: int | None) -> tuple[bytes, int]:
    """The document and its number of pages, which the footer prints once it is known."""
    out = io.BytesIO()
    title = _("Purchase order %(number)s") % {"number": order.number}
    document = SimpleDocTemplate(
        out,
        pagesize=LETTER,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=MARGIN,
        bottomMargin=MARGIN + 12 * mm,
        title=title,
        author=order.buyer,
        invariant=1,
    )
    story = [
        _text(order.buyer, size=11, color=MUTED),
        Spacer(1, 1.5 * mm),
        _text(title, size=20, font=BOLD),
        Spacer(1, 5 * mm),
        _facts(order),
        Spacer(1, 6 * mm),
        _lines(order),
    ]
    rows = _footer(order, title)

    def footer(canvas: Canvas, _document: Any) -> None:
        canvas.setFillColor(MUTED)
        canvas.setFont(REGULAR, 7.5)
        for row, text in enumerate(rows):
            canvas.drawString(LEFT, MARGIN + (1 - row) * 3.5 * mm, text)
        count = _("Page %(number)s of %(count)s") % {
            "number": canvas.getPageNumber(),
            "count": pages,
        }
        canvas.drawRightString(LETTER[0] - LEFT, MARGIN + 3.5 * mm, count)

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue(), document.page


def _facts(order: PrintedOrder) -> Table:
    placed = order.placed_at is not None
    pairs = [
        (_("Supplier"), order.supplier),
        (_("Status"), _("Ordered") if placed else _("Approved")),
        (_("Approved on"), _moment(order.approved_at)),
        (_("Currency"), order.currency or _("Not set")),
    ]
    if order.placed_at is not None:
        pairs += [
            (_("Order reference"), order.order_reference or ""),
            (_("Marked as ordered on"), _moment(order.placed_at)),
        ]
    cells = [
        [_text(label, size=8, color=MUTED), _text(value, size=10, font=BOLD)]
        for label, value in pairs
    ]
    rows = [cells[start : start + 2] for start in range(0, len(cells), 2)]
    table = Table(rows, colWidths=[WIDTH * 0.6, WIDTH * 0.4])
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (0, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LINEABOVE", (0, 0), (-1, 0), 0.75, RULE),
                ("LINEBELOW", (0, -1), (-1, -1), 0.75, RULE),
            ]
        )
    )
    return table


def _lines(order: PrintedOrder) -> Table:
    heads = [_("SKU"), _("Item"), _("Quantity"), _("Unit cost"), _("Amount")]
    rows: list[list[Any]] = [
        [_text(head, size=8, font=BOLD, right=column > 1) for column, head in enumerate(heads)]
    ]
    for line in order.lines:
        packs = _packs(line)
        rows.append(
            [
                _text(line.sku),
                [_text(line.name), _text(packs, size=8, color=MUTED)],
                _text(_units(line.quantity, line.stock_unit), right=True),
                _text(_money(line.unit_cost), right=True),
                _text(_money(line.amount), right=True),
            ]
        )
    total = _("Total (%(currency)s)") % {"currency": order.currency} if order.currency else None
    rows.append(
        [
            _text(total or _("Total"), size=10, font=BOLD, right=True),
            "",
            "",
            "",
            _text(_money(order.total), size=10, font=BOLD, right=True),
        ]
    )
    table = Table(
        rows,
        colWidths=[WIDTH * share for share in (0.16, 0.36, 0.18, 0.14, 0.16)],
        repeatRows=1,
        splitInRow=1,  # a text of the longest length can be higher than a page
    )
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BACKGROUND", (0, 0), (-1, 0), SHADE),
                ("LINEBELOW", (0, 1), (-1, -2), 0.5, RULE),
                ("LINEABOVE", (0, -1), (-1, -1), 1, INK),
                ("SPAN", (0, -1), (3, -1)),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("NOSPLIT", (0, -2), (-1, -1)),  # the total never stands alone on a page
            ]
        )
    )
    return table


def _packs(line: PrintedLine) -> str:
    """ "2 × 12 bags per box". Without the count when the quantity is not in whole packs."""
    label = pack_label(line.pack_size, line.stock_unit, line.pack_unit)
    packs, rest = divmod(line.quantity, line.pack_size)
    return label if rest else f"{number_text(packs)} × {label}"


def _units(quantity: Decimal, unit: str) -> str:
    return f"{number_text(quantity)} {UNITS[unit].name(1 if quantity == 1 else 2)}"


def _money(value: Decimal) -> str:
    """At least two decimals, and those of a unit cost that has more."""
    whole, _dot, decimals = f"{value:,f}".partition(".")
    return f"{whole}.{decimals.rstrip('0').ljust(2, '0')}"


def _moment(value: datetime) -> str:
    return f"{formats.date_format(value)}, {value:%H:%M} UTC"


def _footer(order: PrintedOrder, title: str) -> list[str]:
    return [
        _(
            "Document of %(moment)s. The order can be cancelled later: check its status in the "
            "system."
        )
        % {"moment": _moment(order.created_at)},
        f"{title} · {_('Contents code')}: {order.content_hash}",
    ]


def _text(
    text: str, *, size: float = 9, font: str = REGULAR, color: Any = INK, right: bool = False
) -> Paragraph:
    return Paragraph(escape(_printable(text)), _style(size, font, color, right))


@cache
def _style(size: float, font: str, color: Any, right: bool) -> ParagraphStyle:
    return ParagraphStyle(
        "text",
        fontName=font,
        fontSize=size,
        leading=size * 1.3,
        textColor=color,
        splitLongWords=1,
        alignment=TA_RIGHT if right else TA_LEFT,
    )


@cache
def _load_fonts() -> None:
    for name in (REGULAR, BOLD):
        file = FONTS / f"{name if '-' in name else name + '-Regular'}.ttf"
        pdfmetrics.registerFont(TTFont(name, str(file)))


def _printable(text: str) -> str:
    _load_fonts()
    known = pdfmetrics.getFont(REGULAR).face.charToGlyph  # type: ignore[attr-defined]
    text = re.sub(r"\s+", " ", text)
    return "".join(ch if ord(ch) in known else f"[U+{ord(ch):04X}]" for ch in text)
