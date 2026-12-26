"""The one definition of a stock quantity (every quantity is a decimal, whatever its unit).

A quantity is an exact decimal with at most 3 decimal places (the same thousandth as net
content), stored as numeric(14,3). It is never a float and it is never rounded: a value that does
not fit is refused, on every write path.

`QuantityField` refuses what PostgreSQL would otherwise change silently: numeric(14,3) ROUNDS
2.1255 to 2.126 on insert, before any CheckConstraint sees it. `full_clean()` catches that, but
`save()`, `bulk_create()` and `update()` do not call it, so the field checks again when the value is
prepared for the database.

The constraints bound the value on both sides. The upper bound also refuses NaN written by raw
SQL: PostgreSQL stores NaN in a numeric column and sorts it above every number, so NaN passes `> 0`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

QUANTITY_MAX_DIGITS = 14
QUANTITY_DECIMAL_PLACES = 3
QUANTITY_STEP = Decimal("0.001")  # the smallest quantity above zero
QUANTITY_MAX = Decimal("99999999999.999")

_exact = DecimalValidator(QUANTITY_MAX_DIGITS, QUANTITY_DECIMAL_PLACES)


class QuantityField(models.DecimalField):
    """numeric(14,3) that raises ValidationError instead of rounding or accepting a float."""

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
        if value is not None and not hasattr(value, "as_sql"):
            value = self.to_python(value)
            _exact(value)
        return super().get_db_prep_save(value, connection)


def positive_quantity(**kwargs: Any) -> QuantityField:
    """A quantity above zero. Pair it with `positive_quantity_check`."""
    return QuantityField(validators=[MinValueValidator(QUANTITY_STEP)], **kwargs)


def positive_quantity_check(field: str) -> models.Q:
    return models.Q(**{f"{field}__gt": 0, f"{field}__lte": QUANTITY_MAX})
