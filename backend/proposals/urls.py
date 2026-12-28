from rest_framework.routers import SimpleRouter

from . import views

app_name = "proposals"

router = SimpleRouter()
router.register("proposal-runs", views.ProposalRunViewSet, basename="proposalrun")
router.register("proposals", views.ProposalViewSet, basename="proposal")
router.register("proposal-lines", views.ProposalLineViewSet, basename="proposalline")
router.register("item-plans", views.ItemPlanViewSet, basename="itemplan")
router.register("risk-checks", views.RiskCheckViewSet, basename="riskcheck")

urlpatterns = router.urls
