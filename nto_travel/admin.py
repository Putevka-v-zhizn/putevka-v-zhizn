from django.contrib import admin

from .models import NtoApplicationEvent, NtoCampaign, NtoConsentRevision, NtoProfile
from .presentation import EVENT_LABELS


@admin.register(NtoApplicationEvent)
class NtoApplicationEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "application_id", "event_label", "actor")
    list_filter = ("action", "created_at")
    search_fields = ("=application__id", "actor__username")
    fields = ("created_at", "application", "actor", "event_label", "old_status", "new_status", "comment")
    readonly_fields = fields

    @admin.display(description="Событие", ordering="action")
    def event_label(self, obj):
        return EVENT_LABELS.get(obj.action, obj.action)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        match = request.resolver_match
        if obj is None or match is None or not request.user.has_perm("auth.delete_user"):
            return False

        # Django checks related objects' permissions while collecting a user deletion.
        return match.url_name == "auth_user_delete" or (
            match.url_name == "auth_user_changelist" and request.POST.get("action") == "delete_selected"
        )


class NtoManageAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_superuser or request.user.has_perm("nto_travel.manage_nto_campaign")

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(NtoCampaign)
class NtoCampaignAdmin(NtoManageAdmin):
    list_display = ("name", "academic_year", "state", "opens_at", "closes_at")
    list_filter = ("state",)


@admin.register(NtoProfile)
class NtoProfileAdmin(NtoManageAdmin):
    list_display = ("name", "campaign", "final_city", "external_code", "is_active")
    list_filter = ("campaign", "is_active")
    search_fields = ("name", "external_code", "final_city")


@admin.register(NtoConsentRevision)
class NtoConsentRevisionAdmin(NtoManageAdmin):
    list_display = ("version", "published_at")
    def has_change_permission(self, request, obj=None):
        return False if obj else super().has_change_permission(request, obj)
