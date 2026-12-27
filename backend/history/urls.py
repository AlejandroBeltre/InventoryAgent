from rest_framework.routers import SimpleRouter

from . import views

app_name = "history"

router = SimpleRouter()
router.register("sales", views.SaleViewSet, basename="sale")
router.register("purchases", views.PurchaseViewSet, basename="purchase")
router.register("stock-records", views.StockRecordViewSet, basename="stockrecord")
router.register("stock-adjustments", views.StockAdjustmentViewSet, basename="stockadjustment")
router.register("stockout-periods", views.StockoutPeriodViewSet, basename="stockoutperiod")
router.register("stock-overview", views.StockOverviewViewSet, basename="stockoverview")

urlpatterns = router.urls
