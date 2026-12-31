"""GET /api/schema/: the OpenAPI schema (S2-25), YAML by default, JSON with
`Accept: application/json` or `?format=json`.

Exposure (owner decision pending, options in the S2-25 PR): served only when
settings.API_SCHEMA_ENABLED is on (default: on with DJANGO_DEBUG, off otherwise), and then only
to an authenticated user with an active membership (the project's default permission). When the
setting is off the answer is a 404 for everyone, before authentication. No Swagger UI or Redoc
page is served and no asset is loaded from a CDN: the committed backend/openapi.yaml is the file
to hand to tools.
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
from tenants.api import TenantAPIView

from .openapi import build_schema


class ApiDocsView(SpectacularSwaggerView):
    """Serve the local interactive UI while keeping schema access tenant-authenticated."""

    permission_classes = [AllowAny]
    authentication_classes = []
    url_name = "api-schema"

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        if not settings.API_SCHEMA_ENABLED:
            raise NotFound()
        super().initial(request, *args, **kwargs)


class ApiSchemaView(TenantAPIView):
    permission_classes = [TenantRequired]
    renderer_classes = [OpenApiYamlRenderer, OpenApiJsonRenderer2]

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        # Checked before authentication and permissions: when off, the route answers like an
        # unknown object to everyone.
        if not settings.API_SCHEMA_ENABLED:
            raise NotFound()
        super().initial(request, *args, **kwargs)

    def handle_exception(self, exc: Exception) -> Response:
        # Errors are the project's JSON error body, like every other endpoint, not YAML.
        self.request.accepted_renderer = JSONRenderer()
        self.request.accepted_media_type = JSONRenderer.media_type
        return super().handle_exception(exc)

    @extend_schema(exclude=True)
    def get(self, request: Request) -> Response:
        response = Response(build_schema())
        response["Cache-Control"] = "no-store"
        return response
