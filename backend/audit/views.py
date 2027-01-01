"""GET audit-events/csv/: the whole audit log of the caller's tenant, for administrators (FR-A5).

The tenant comes from the caller, as everywhere. There is no other route: the log cannot be written
or changed through the API.
"""

from __future__ import annotations

from accounts.permissions import require
from accounts.roles import Action
from django.http import FileResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.request import Request
from tenants.api import TenantAPIView

from core.downloads import CSV_TYPE, AnyAcceptNegotiation, file_headers

from .export import write_csv


class AuditExportView(TenantAPIView):
    permission_classes = [require(Action.VIEW_AUDIT_LOG)]
    content_negotiation_class = AnyAcceptNegotiation

    @extend_schema(responses={(200, CSV_TYPE): OpenApiTypes.BINARY})
    def get(self, request: Request) -> FileResponse:
        """Every audit event of the organisation, oldest first, with headers in the caller's
        language."""
        name = f"audit-log-{timezone.now().date().isoformat()}.csv"
        return FileResponse(write_csv(), content_type=CSV_TYPE, headers=file_headers(name))
