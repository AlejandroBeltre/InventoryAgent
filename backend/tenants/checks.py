"""System checks that make the tenant-scoping invariants structural.

They run under `manage.py check` (and so in CI) and fail the build, not a review.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.apps import AppConfig, apps
from django.conf import settings
from django.core.checks import CheckMessage, Error, register
from django.db import models

from .models import TenantManager, TenantOwnedModel
from .soft_delete import LIVE, SoftDeletableModel, SoftDeleteManager

# Framework apps whose models are not tenant data. Project apps must classify
# every model: tenant-owned, or listed in settings.TENANT_EXEMPT_MODELS.
_FRAMEWORK_APP_PREFIXES = ("django.", "rest_framework")


def check_tenant_owned_model(model: type[models.Model]) -> list[CheckMessage]:
    """E001 managers, E002 implicit M2M, E003 non-tenant uniqueness."""
    label = model._meta.label
    errors: list[CheckMessage] = []
    for kind, manager in (("default", model._default_manager), ("base", model._base_manager)):
        if not isinstance(manager, TenantManager):
            errors.append(
                Error(
                    f"{label}: the {kind} manager is {type(manager).__name__}, "
                    "not a TenantManager.",
                    hint="Declare no manager before `objects`, and inherit TenantOwnedModel.Meta.",
                    obj=model,
                    id="tenants.E001",
                )
            )
    for m2m in model._meta.many_to_many:
        through: Any = m2m.remote_field.through
        if through._meta.auto_created or not issubclass(through, TenantOwnedModel):
            errors.append(
                Error(
                    f"{label}.{m2m.name}: many-to-many needs an explicit through model "
                    "that is itself a TenantOwnedModel.",
                    obj=model,
                    id="tenants.E002",
                )
            )
    for field in model._meta.concrete_fields:
        if field.unique and not field.primary_key:
            errors.append(
                Error(
                    f"{label}.{field.name}: unique=True is global across tenants.",
                    hint='Use UniqueConstraint(fields=["tenant", ...]) instead.',
                    obj=model,
                    id="tenants.E003",
                )
            )
    for fields in model._meta.unique_together:
        if "tenant" not in fields:
            errors.append(
                Error(
                    f"{label}: unique_together {fields} must include 'tenant'.",
                    obj=model,
                    id="tenants.E003",
                )
            )
    global_ok = set(getattr(settings, "TENANT_GLOBAL_UNIQUE_CONSTRAINTS", []))
    for constraint in model._meta.constraints:
        if isinstance(constraint, models.UniqueConstraint) and "tenant" not in constraint.fields:
            if not constraint.expressions and constraint.name not in global_ok:
                errors.append(
                    Error(
                        f"{label}: UniqueConstraint {constraint.name!r} must include 'tenant'.",
                        obj=model,
                        id="tenants.E003",
                    )
                )
    return errors


def check_soft_deletable_model(model: type[models.Model]) -> list[CheckMessage]:
    """E005: live-only managers, and uniqueness that ignores deleted rows."""
    label = model._meta.label
    problems = [
        f"the {kind} manager is {type(manager).__name__}, not a SoftDeleteManager."
        for kind, manager in (("default", model._default_manager), ("base", model._base_manager))
        if not isinstance(manager, SoftDeleteManager)
    ]
    problems += [
        f"UniqueConstraint {constraint.name!r} must use condition=LIVE."
        for constraint in model._meta.constraints
        if isinstance(constraint, models.UniqueConstraint) and constraint.condition != LIVE
    ]
    if model._meta.unique_together:
        problems.append("unique_together also counts deleted rows; use UniqueConstraint.")
    return [Error(f"{label}: {text}", obj=model, id="tenants.E005") for text in problems]


def check_model_classified(model: type[models.Model], exempt: Iterable[str]) -> list[CheckMessage]:
    """E004: a project-app model must be tenant-owned or explicitly exempt."""
    if issubclass(model, TenantOwnedModel) or model._meta.label in set(exempt):
        return []
    if model._meta.auto_created:
        return []  # implicit M2M tables are rejected by E002 on the owning model
    return [
        Error(
            f"{model._meta.label} is neither a TenantOwnedModel nor listed in "
            "settings.TENANT_EXEMPT_MODELS.",
            obj=model,
            id="tenants.E004",
        )
    ]


@register()
def check_tenant_models(
    app_configs: Iterable[AppConfig] | None = None, **kwargs: Any
) -> list[CheckMessage]:
    configs = list(app_configs) if app_configs is not None else list(apps.get_app_configs())
    exempt = getattr(settings, "TENANT_EXEMPT_MODELS", [])
    errors: list[CheckMessage] = []
    for config in configs:
        project_app = not config.name.startswith(_FRAMEWORK_APP_PREFIXES)
        for model in config.get_models():
            if issubclass(model, TenantOwnedModel):
                errors.extend(check_tenant_owned_model(model))
                if issubclass(model, SoftDeletableModel):
                    errors.extend(check_soft_deletable_model(model))
            elif project_app:
                errors.extend(check_model_classified(model, exempt))
    return errors
