from django.urls import URLPattern, URLResolver, include, path

from core.health import health
from core.schema_view import ApiDocsView, ApiSchemaView

urlpatterns: list[URLPattern | URLResolver] = [
    path("health", health, name="health"),
    # S2-25: the OpenAPI schema; off unless API_SCHEMA_ENABLED (see core/schema_view.py).
    path("api/schema/", ApiSchemaView.as_view(), name="api-schema"),
    path("api/docs/", ApiDocsView.as_view(), name="api-docs"),
    path("api/auth/", include("accounts.urls")),
    path("api/", include("accounts.member_urls")),
    path("api/", include("catalog.urls")),
    path("api/", include("policies.urls")),
    path("api/", include("history.urls")),
    path("api/", include("imports.urls")),
    path("api/", include("forecasts.urls")),
    path("api/", include("proposals.urls")),
    path("api/", include("alerts.urls")),
    path("api/", include("audit.urls")),
]
