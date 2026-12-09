from django.urls import URLPattern, URLResolver, path

from core.health import health

urlpatterns: list[URLPattern | URLResolver] = [
    path("health", health, name="health"),
]
