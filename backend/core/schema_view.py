"""GET /api/schema/: the OpenAPI schema (S2-25), YAML by default, JSON with
`Accept: application/json` or `?format=json`. GET /api/docs/: the Swagger UI page that reads it.

Exposure: both are served only when settings.API_SCHEMA_ENABLED is on (default: on with
DJANGO_DEBUG, off otherwise). The schema then needs an authenticated user with an active membership
(the project's default permission). The page itself is public: it is a static shell, the same for
every caller except for Django's random CSRF value. It holds no schema and no tenant data, and asks
for an access token to load the schema. When the setting is off the answer is a 404 for everyone,
before authentication. The page's assets come from this server (drf-spectacular-sidecar), never from
a CDN.
"""

from __future__ import annotations

from typing import Any

from accounts.permissions import TenantRequired
from django.conf import settings
from drf_spectacular.renderers import OpenApiJsonRenderer2, OpenApiYamlRenderer
from drf_spectacular.utils import extend_schema
from drf_spectacular.views import SpectacularSwaggerView
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from tenants.api import TenantAPIView, TenantContextMixin

from .openapi import build_schema


class _JsonErrorsView(APIView):
    """Errors are the project's JSON error body, like every other endpoint, not YAML or HTML."""

    def handle_exception(self, exc: Exception) -> Response:
        self.request.accepted_renderer = JSONRenderer()
        self.request.accepted_media_type = JSONRenderer.media_type
        return super().handle_exception(exc)


class ApiDocsView(_JsonErrorsView, TenantContextMixin, SpectacularSwaggerView):
    """Serve the local interactive UI while keeping schema access tenant-authenticated."""

    permission_classes = [AllowAny]
    authentication_classes = []
    url_name = "api-schema"

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        if not settings.API_SCHEMA_ENABLED:
            raise NotFound()
        super().initial(request, *args, **kwargs)


class ApiSchemaView(_JsonErrorsView, TenantAPIView):
    permission_classes = [TenantRequired]
    renderer_classes = [OpenApiYamlRenderer, OpenApiJsonRenderer2]

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        # Checked before authentication and permissions: when off, the route answers like an
        # unknown object to everyone.
        if not settings.API_SCHEMA_ENABLED:
            raise NotFound()
        super().initial(request, *args, **kwargs)

    @extend_schema(exclude=True)
    def get(self, request: Request) -> Response:
        response = Response(build_schema())
        response["Cache-Control"] = "no-store"
        return response
