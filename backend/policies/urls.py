from rest_framework.routers import SimpleRouter

from . import views

app_name = "policies"

router = SimpleRouter()
router.register("policy-settings", views.PolicySettingsViewSet, basename="policysettings")

urlpatterns = router.urls
