"""REST endpoints for categories, items, suppliers, supplier parts and locations (FR-B1, FR-G1).

Rules every view here follows:

* Every viewset adds `TenantContextMixin` first, so the tenant comes from the authenticated user.
  Querysets use the tenant-scoped default manager only.
* Reads need Action.VIEW, writes need Action.EDIT_DATA (admin and buyer), through
  `accounts.permissions.require`.
* Categories, items, suppliers and supplier parts are never deleted by users (owner policy
  2026-12-21): they are deactivated by an update (`is_active`), so DELETE is 405. A record support
  has marked
  deleted (support/services.py) is hidden by the default manager, so it is a 404 here.
  Purchases keep referring to a deactivated part.
* Every successful mutation records ONE audit event in the same transaction. A refusal (a
  validation error, a conflict, a permission) records nothing and writes nothing. An update that
  changes nothing writes no event, because nothing was mutated.
* Failures are {"code", "detail"} with a stable code; a unique-constraint race is a 400, never a
  500.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, ClassVar, cast

from accounts.permissions import require
from accounts.roles import Action
from audit.services import record_created, record_updated, snapshot
from django.core.exceptions import ObjectDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from forecasts import summaries
from forecasts.runs import latest_completed_run
from rest_framework import status, viewsets
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from tenants.api import TenantContextMixin
from tenants.exceptions import TenantMismatch

from .api_errors import api_error
from .filters import (
    ORDERING_PARAM,
    SEARCH_PARAM,
    QueryFilter,
    StrictOrderingFilter,
    StrictSearchFilter,
    parse_bool_param,
    parse_id_param,
    parse_unit_param,
)
from .models import Category, Item, Location, Supplier, SupplierPart
from .pagination import CatalogPagination
from .serializers import (
    CategorySerializer,
    ItemRowSerializer,
    ItemSerializer,
    LocationSerializer,
    SupplierPartSerializer,
    SupplierSerializer,
    UnitListSerializer,
)
from .units import ALL_CODES, UNITS

# Built once: `require()` creates a class, so doing it per request would make a new class each time.
CAN_VIEW = require(Action.VIEW)
CAN_EDIT_DATA = require(Action.EDIT_DATA)
_READ_PERMISSIONS: tuple[BasePermission, ...] = (CAN_VIEW(),)
_WRITE_PERMISSIONS: tuple[BasePermission, ...] = (CAN_EDIT_DATA(),)
# The tenant is implied by the event itself; deleted_at is always null on a row a client can write.
AUDIT_EXCLUDE = ("tenant", "deleted_at")


class CatalogViewSet(TenantContextMixin, viewsets.GenericViewSet[Any]):
    """Shared behaviour: permissions, strict list parameters, locked and audited writes."""

    renderer_classes = [JSONRenderer]
    # The DRF default is TenantRequired; this is the explicit read permission. Writes are
    # switched to EDIT_DATA in get_permissions(): there is no per-method path that skips both.
    permission_classes = [CAN_VIEW]
    pagination_class = CatalogPagination
    filter_backends = [StrictSearchFilter, StrictOrderingFilter]

    search_fields: ClassVar[list[str]] = []
    ordering_map: ClassVar[dict[str, str]] = {"id": "id"}
    default_ordering: ClassVar[list[str]] = ["id"]
    query_filters: ClassVar[dict[str, QueryFilter]] = {}
    # Parameters a view applies itself in filter_queryset, each with its parser (for the schema).
    extra_params: ClassVar[dict[str, Callable[[str, str], Any]]] = {}

    def get_permissions(self) -> list[BasePermission]:
        # The permission classes hold no per-request state, so shared instances are safe.
        safe = self.request.method in SAFE_METHODS
        return list(_READ_PERMISSIONS if safe else _WRITE_PERMISSIONS)

    def filter_queryset(self, queryset: Any) -> Any:
        for param, query_filter in self.query_filters.items():
            raw = self.request.query_params.get(param)
            if raw is not None:
                queryset = queryset.filter(**{query_filter.lookup: query_filter.parse(param, raw)})
        return super().filter_queryset(queryset)

    def get_object(self, *, for_update: bool = False) -> Any:
        """One row of the current tenant, by pk. List filters never apply to a detail request.

        A missing row and another tenant's row are the same 404.
        """
        pk = str(self.kwargs["pk"])
        if not re.fullmatch(r"[1-9][0-9]*", pk):
            # "+1", " 1", "007" and non-ASCII digits all make int() succeed: one URL per object.
            raise api_error(
                "not_found", _("The object was not found."), status_code=status.HTTP_404_NOT_FOUND
            )
        queryset = self.get_queryset()
        if for_update:
            queryset = queryset.select_for_update(of=("self",))
        try:
            obj = queryset.get(pk=self.kwargs["pk"])
        except (ObjectDoesNotExist, ValueError, TypeError, DjangoValidationError):
            raise api_error(
                "not_found", _("The object was not found."), status_code=status.HTTP_404_NOT_FOUND
            ) from None
        self.check_object_permissions(self.request, obj)
        return obj

    def _save(self, serializer: Any) -> Any:
        """serializer.save() in a savepoint. A race lost after validation becomes a 400.

        Two requests can both pass validation and one then hits the unique constraint, or support
        can delete a referenced record in between (TenantMismatch from the tenant check of the
        reference, IntegrityError from the live-parent trigger). The input is validated again on a
        fresh serializer: if that now reports the problem it is raised as a normal validation
        error; anything else is re-raised unchanged.
        """
        try:
            with transaction.atomic():
                return serializer.save()
        except (IntegrityError, TenantMismatch):
            fresh = self.get_serializer(
                serializer.instance, data=serializer.initial_data, partial=serializer.partial
            )
            fresh.is_valid(raise_exception=True)
            raise


class ListMixin(CatalogViewSet):
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        allowed = {
            "page",
            "page_size",
            SEARCH_PARAM,
            ORDERING_PARAM,
            *self.query_filters,
            *self.extra_params,
        }
        unknown = sorted(set(request.query_params) - allowed)
        if unknown:
            raise api_error(
                "unknown_parameter",
                _("Unknown query parameter: %(param)s.") % {"param": unknown[0]},
                param=unknown[0],
            )
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is None:
            raise RuntimeError("CatalogPagination must paginate every list")
        return self.get_paginated_response(self.get_serializer(page, many=True).data)


class RetrieveMixin(CatalogViewSet):
    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return Response(self.get_serializer(self.get_object()).data)


class CreateMixin(CatalogViewSet):
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            obj = self._save(serializer)
            record_created(actor=cast(Any, request.user), obj=obj, exclude=AUDIT_EXCLUDE)
        return Response(self.get_serializer(obj).data, status=status.HTTP_201_CREATED)


class UpdateMixin(CatalogViewSet):
    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        partial = bool(kwargs.pop("partial", False))
        with transaction.atomic():
            instance = self.get_object(for_update=True)
            before = snapshot(instance, AUDIT_EXCLUDE)
            serializer = self.get_serializer(instance, data=request.data, partial=partial)
            serializer.is_valid(raise_exception=True)
            obj = self._save(serializer)
            if snapshot(obj, AUDIT_EXCLUDE) != before:
                record_updated(
                    actor=cast(Any, request.user), before=before, obj=obj, exclude=AUDIT_EXCLUDE
                )
        return Response(self.get_serializer(obj).data)

    def partial_update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)


class CategoryViewSet(ListMixin, RetrieveMixin, CreateMixin, UpdateMixin):
    """Item categories. No delete: deactivate with PATCH {"is_active": false}."""

    serializer_class = CategorySerializer
    search_fields = ["name"]
    ordering_map = {"id": "id", "name": "name", "is_active": "is_active"}
    default_ordering = ["name"]
    query_filters = {"is_active": QueryFilter("is_active", parse_bool_param)}

    def get_queryset(self) -> Any:
        return Category.objects.all()


class ItemViewSet(
    ListMixin,
    RetrieveMixin,
    CreateMixin,
    UpdateMixin,
):
    """Items. No delete: deactivate with PATCH {"is_active": false}."""

    serializer_class = ItemSerializer
    search_fields = ["sku", "name"]
    ordering_map = {
        "id": "id",
        "sku": "sku",
        "name": "name",
        "stock_unit": "stock_unit",
        "is_active": "is_active",
    }
    default_ordering = ["sku"]
    query_filters = {
        "is_active": QueryFilter("is_active", parse_bool_param),
        "stock_unit": QueryFilter("stock_unit", parse_unit_param),
        "category": QueryFilter("category_id", parse_id_param),
    }

    def get_queryset(self) -> Any:
        return Item.objects.select_related("category")

    def get_serializer_class(self) -> Any:
        return ItemRowSerializer if self.action == "list" else ItemSerializer

    def paginate_queryset(self, queryset: Any) -> Any:
        page = super().paginate_queryset(queryset)
        summaries.attach(page or [], latest_completed_run())
        return page


class SupplierViewSet(
    ListMixin,
    RetrieveMixin,
    CreateMixin,
    UpdateMixin,
):
    """Suppliers. No delete: deactivate with PATCH {"is_active": false}."""

    serializer_class = SupplierSerializer
    search_fields = ["name"]
    ordering_map = {"id": "id", "name": "name", "is_active": "is_active"}
    default_ordering = ["name"]
    query_filters = {"is_active": QueryFilter("is_active", parse_bool_param)}

    def get_queryset(self) -> Any:
        return Supplier.objects.all()


class SupplierPartViewSet(
    ListMixin,
    RetrieveMixin,
    CreateMixin,
    UpdateMixin,
):
    """Supplier parts. No delete: deactivate with PATCH {"is_active": false}."""

    serializer_class = SupplierPartSerializer
    search_fields = ["item__sku", "item__name", "supplier__name"]
    ordering_map = {
        "id": "id",
        "supplier_name": "supplier__name",
        "item_sku": "item__sku",
        "moq": "moq",
        "pack_size": "pack_size",
        "pack_unit": "pack_unit",
        "lead_time_days": "lead_time_days",
        "unit_cost": "unit_cost",
        "is_active": "is_active",
    }
    default_ordering = ["item_sku", "supplier_name"]
    query_filters = {
        "supplier": QueryFilter("supplier_id", parse_id_param),
        "item": QueryFilter("item_id", parse_id_param),
        "is_active": QueryFilter("is_active", parse_bool_param),
    }

    def get_queryset(self) -> Any:
        return SupplierPart.objects.select_related("supplier", "item")


class LocationViewSet(ListMixin):
    """Locations, read only (one default location per tenant, FR-B5)."""

    serializer_class = LocationSerializer
    search_fields = ["code", "name"]
    ordering_map = {"id": "id", "code": "code", "name": "name"}
    default_ordering = ["code"]

    def get_queryset(self) -> Any:
        return Location.objects.all()


class UnitListView(TenantContextMixin, APIView):
    """The controlled list of units, in the request language (reference data, no tenant rows).

    Needs a signed-in member with Action.VIEW like every catalog read, so it is not public. The
    list is code, identical for every tenant, and is not paginated (it has a fixed, small size).
    """

    renderer_classes = [JSONRenderer]
    permission_classes = [CAN_VIEW]

    @extend_schema(responses={200: UnitListSerializer})
    def get(self, request: Request) -> Response:
        results = [
            {
                "code": code,
                "kind": str(UNITS[code].kind),
                "name": UNITS[code].name(1),
                "name_plural": UNITS[code].name(2),
                "abbreviation": UNITS[code].label_abbreviation(),
            }
            for code in ALL_CODES
        ]
        return Response({"results": results})
