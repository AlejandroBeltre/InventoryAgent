"""The one definition of a stock quantity (every quantity is a decimal, whatever its unit).

A quantity is an exact decimal with at most 3 decimal places (the same thousandth as net
content), stored as numeric(14,3). It is never a float, and the ORM never rounds it: a value that
does not fit is refused.

`QuantityField` refuses what PostgreSQL would otherwise change silently: numeric(14,3) ROUNDS
2.1255 to 2.126 on insert, before any CheckConstraint sees it. `full_clean()` catches that, but
`save()`, `bulk_create()` and `update()` do not call it, so the field checks again when the value is
prepared for the database. A database expression (`F("quantity") * 2`, a bare `Value`) is refused:
its result exists only inside PostgreSQL, where it would be rounded unseen. Read the row under a
lock, compute with Decimal and write the result. `bulk_update()` with plain values works.

Raw SQL is outside this protection: `SET quantity = 2.1255` stores 2.126, and no CheckConstraint on
the column can detect it, because the constraint sees the rounded value. Do not write quantities
with raw SQL.

The constraints bound the value on both sides. The upper bound also refuses NaN written by raw
SQL: PostgreSQL stores NaN in a numeric column and sorts it above every number, so NaN passes `> 0`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator, MinValueValidator
from django.db import models
from django.db.models.expressions import Case, Value, When
from django.db.models.functions import Cast
from django.utils.translation import gettext_lazy as _

QUANTITY_MAX_DIGITS = 14
QUANTITY_DECIMAL_PLACES = 3
QUANTITY_STEP = Decimal("0.001")  # the smallest quantity above zero
QUANTITY_MAX = Decimal("99999999999.999")

_exact = DecimalValidator(QUANTITY_MAX_DIGITS, QUANTITY_DECIMAL_PLACES)


def _is_expression(value: Any) -> bool:
    return hasattr(value, "as_sql") or hasattr(value, "resolve_expression")


def _holds_only_checked_values(expression: Any) -> bool:
    """True for what `bulk_update()` builds from plain values: Cast(Case(When(..., Value))), where
    each Value carries the QuantityField and so passes through its `get_db_prep_save`."""
    if isinstance(expression, Value):
        return expression.value is None or isinstance(
            getattr(expression, "_output_field_or_none", None), QuantityField
        )
    if isinstance(expression, Cast):
        return all(map(_holds_only_checked_values, expression.get_source_expressions()))
    if isinstance(expression, Case):
        return all(map(_holds_only_checked_values, [*expression.cases, expression.default]))
    if isinstance(expression, When):
        return _holds_only_checked_values(expression.result)
    return False


def _refuse_unchecked_expression(value: Any) -> None:
    if not _holds_only_checked_values(value):
        raise TypeError(
            "A quantity cannot be written from a database expression: PostgreSQL would round the "
            "result silently. Compute the value with Decimal and write that."
        )


class QuantityField(models.DecimalField):
    """numeric(14,3) that refuses, instead of rounding, any value it cannot store exactly."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("max_digits", QUANTITY_MAX_DIGITS)
        kwargs.setdefault("decimal_places", QUANTITY_DECIMAL_PLACES)
        super().__init__(*args, **kwargs)

    def to_python(self, value: Any) -> Any:
        if isinstance(value, bool | float):
            raise ValidationError(
                _('Send decimal numbers as strings, for example "12.50".'),
                code="float_not_allowed",
            )
        number = super().to_python(value)
        if number is not None and not number.is_finite():
            raise ValidationError(
                self.error_messages["invalid"], code="invalid", params={"value": value}
            )
        return number

    def get_db_prep_save(self, value: Any, connection: Any) -> Any:
        if _is_expression(value):  # an INSERT; an UPDATE goes through get_placeholder
            _refuse_unchecked_expression(value)
        elif value is not None:
            value = self.to_python(value)
            _exact(value)
        return super().get_db_prep_save(value, connection)

    def get_placeholder(self, value: Any, compiler: Any, connection: Any) -> str:
        """Django hands an UPDATE expression to the field only here."""
        if _is_expression(value):
            _refuse_unchecked_expression(value)
        return "%s"


def positive_quantity(**kwargs: Any) -> QuantityField:
    """A quantity above zero. Pair it with `positive_quantity_check`."""
    return QuantityField(validators=[MinValueValidator(QUANTITY_STEP)], **kwargs)


def positive_quantity_check(field: str) -> models.Q:
    return models.Q(**{f"{field}__gt": 0, f"{field}__lte": QUANTITY_MAX})
