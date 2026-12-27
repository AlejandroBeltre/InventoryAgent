from rest_framework.routers import SimpleRouter

from . import views

app_name = "alerts"

router = SimpleRouter()
router.register("alerts", views.AlertViewSet, basename="alert")

urlpatterns = router.urls
