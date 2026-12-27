from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "imports"

router = SimpleRouter()
router.register("imports", views.ImportViewSet, basename="import")
router.register("import-errors", views.ImportErrorViewSet, basename="importerror")

# Before the router: its detail route would read "options" as an id.
urlpatterns = [
    path("imports/options/", views.ImportOptionsView.as_view(), name="options"),
    path("imports/templates/<str:entity>/", views.ImportTemplateView.as_view(), name="template"),
    *router.urls,
]
