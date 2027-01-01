from django.urls import path

from . import views

app_name = "audit"

urlpatterns = [path("audit-events/csv/", views.AuditExportView.as_view(), name="export")]
