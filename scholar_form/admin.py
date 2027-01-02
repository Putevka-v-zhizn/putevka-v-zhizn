from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db import IntegrityError, models

from scholar_form.forms import UserInfoForm
from scholar_form.models import (
    InterviewInstruction,
    ScholarVideo,
    Selection,
    SelectionDirection,
    UserInfo,
    UserPersonalData,
    VideoInstruction,
)


class UserAdmin(BaseUserAdmin):
    inlines = []

    def has_userinfo(self, obj):
        return hasattr(obj, 'userinfo')
    has_userinfo.short_description = 'Анкета'
    has_userinfo.boolean = True

    list_display = BaseUserAdmin.list_display + ('has_userinfo',)

@admin.register(ScholarVideo)
class ScholarVideoAdmin(admin.ModelAdmin):
    list_display = ("user", "selection_application")
    list_filter = ("updated_at",)
    raw_id_fields = ("user", "selection_application")

    def has_add_permission(self, request):
        return not settings.SCHOLAR_VIDEO_WRITES_PAUSED and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return not settings.SCHOLAR_VIDEO_WRITES_PAUSED and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not settings.SCHOLAR_VIDEO_WRITES_PAUSED and super().has_delete_permission(request, obj)


class UserPersonalDataInline(admin.StackedInline):
    model = UserPersonalData


@admin.register(VideoInstruction)
class VideoInstructionAdmin(admin.ModelAdmin):
    list_display = ("title", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("title", "text", "url")
    ordering = ("-updated_at",)

    def has_add_permission(self, request):
        if VideoInstruction.objects.exists():
            return False
        return super().has_add_permission(request)


@admin.register(InterviewInstruction)
class InterviewInstructionAdmin(admin.ModelAdmin):
    list_display = ("title", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("title", "text", "url")
    ordering = ("-updated_at",)

    def has_add_permission(self, request):
        if InterviewInstruction.objects.exists():
            return False
        return super().has_add_permission(request)


class SelectionDirectionAdmin(admin.ModelAdmin):
    list_display = ("name", "code")
    search_fields = ("name", "code")


class SelectionAdmin(admin.ModelAdmin):
    list_display = ("direction", "academic_year", "state", "opens_at", "closes_at")
    list_filter = ("direction", "state")
    list_select_related = ("direction",)

    def has_delete_permission(self, request, obj=None):
        return False

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except IntegrityError as error:
            diagnostics = getattr(error.__cause__, "diag", None)
            if getattr(diagnostics, "constraint_name", None) != "selection_published_no_overlap":
                raise

        # Django has rolled back the first save. Validate again to show the
        # conflict with the season published by the concurrent transaction.
        return super().changeform_view(request, object_id, form_url, extra_context)


if settings.SELECTION_ADMIN_ENABLED:
    admin.site.register(SelectionDirection, SelectionDirectionAdmin)
    admin.site.register(Selection, SelectionAdmin)
