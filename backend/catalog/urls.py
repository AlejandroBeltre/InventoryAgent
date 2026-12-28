from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "catalog"

router = SimpleRouter()
router.register("categories", views.CategoryViewSet, basename="category")
router.register("items", views.ItemViewSet, basename="item")
router.register("suppliers", views.SupplierViewSet, basename="supplier")
router.register("supplier-parts", views.SupplierPartViewSet, basename="supplierpart")
router.register("locations", views.LocationViewSet, basename="location")

urlpatterns = [*router.urls, path("units/", views.UnitListView.as_view(), name="unit-list")]
