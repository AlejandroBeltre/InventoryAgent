from __future__ import annotations

from rest_framework import serializers

from .messages import render
from .models import Alert, Code


class AlertSerializer(serializers.ModelSerializer[Alert]):
    code = serializers.ChoiceField(choices=Code.values)
    params = serializers.DictField(help_text="The ids and numbers in the message.")
    message = serializers.SerializerMethodField()

    class Meta:
        model = Alert
        fields = ["id", "code", "params", "message", "created_at"]
        read_only_fields = fields

    def get_message(self, alert: Alert) -> str:
        return render(alert.code, alert.params)
