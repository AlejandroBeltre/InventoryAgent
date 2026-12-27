from rest_framework.routers import SimpleRouter

from . import views

app_name = "forecasts"

router = SimpleRouter()
router.register("forecast-runs", views.ForecastRunViewSet, basename="forecastrun")
router.register("forecasts", views.ForecastViewSet, basename="forecast")

urlpatterns = router.urls
