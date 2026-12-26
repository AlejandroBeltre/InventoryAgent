from django.apps import AppConfig


class SupportConfig(AppConfig):
    """Operator procedures. No models and no routes: nothing here is reachable over HTTP."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "support"
