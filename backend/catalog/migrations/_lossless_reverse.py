"""Shared by catalog 0005 and history 0002. Not a migration (Django skips "_" names)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from django.db.models.functions import Floor

INTEGER_MAX = 2_147_483_647  # the integer columns quantities had before


def refuse_lossy_reverse(app_label: str, fields: dict[str, tuple[str, ...]]) -> Callable[..., None]:
    """The reverse step of the decimal-quantities migrations: {model: field names}.

    Going back to integer columns would ROUND 2.5 to 3 without an error. This stops the reverse
    first, naming the columns, if any stored value is not whole or does not fit an integer column.
    """

    def check(apps: Any, schema_editor: Any) -> None:
        problems: list[str] = []
        for model_name, names in fields.items():
            rows = apps.get_model(app_label, model_name)._base_manager.using(
                schema_editor.connection.alias
            )
            for name in names:
                lossy = rows.exclude(
                    **{name: Floor(name), f"{name}__gte": -INTEGER_MAX, f"{name}__lte": INTEGER_MAX}
                ).count()
                if lossy:
                    problems.append(f"{app_label}.{model_name}.{name}: {lossy} row(s)")
        if problems:
            raise RuntimeError(
                "Cannot go back to whole-number quantities: these columns hold fractions or values "
                f"beyond the integer range ({'; '.join(problems)}). Nothing was changed."
            )

    return check
