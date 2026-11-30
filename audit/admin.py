from django.contrib import admin

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only audit trail (SPEC-E1, CA-E1-18): nobody adds, changes or deletes events here."""

    list_display = ("occurred_at", "action", "actor", "target_type", "target_id", "source_ip")
    list_filter = ("action",)
    list_select_related = ("actor",)
    search_fields = ("target_id",)
    date_hierarchy = "occurred_at"
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
