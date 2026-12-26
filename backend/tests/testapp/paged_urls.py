"""Test-only URL conf for the S2-03 harness meta-tests (paginated lists, foreign keys)."""

from rest_framework.routers import SimpleRouter

from . import api

router = SimpleRouter()
router.register("paged-widgets", api.PagedWidgetViewSet, basename="paged-widget")
router.register("boundary-widgets", api.BoundaryLeakWidgetViewSet, basename="boundary-widget")
router.register(
    "boundary-at-least-widgets",
    api.BoundaryAtLeastLeakWidgetViewSet,
    basename="boundary-at-least-widget",
)
router.register(
    "counted-not-listed-widgets",
    api.CountedNotListedWidgetViewSet,
    basename="counted-not-listed-widget",
)
router.register("filtered-widgets", api.FilteredWidgetViewSet, basename="filtered-widget")
router.register("parts", api.PartViewSet, basename="part")
router.register("leaky-parts", api.LeakyPartViewSet, basename="leaky-part")
router.register("oracle-parts", api.OraclePartViewSet, basename="oracle-part")

urlpatterns = router.urls
