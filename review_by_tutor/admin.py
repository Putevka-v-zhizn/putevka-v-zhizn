from symtable import Class

from django import forms
from django.contrib import admin
from django.utils.decorators import method_decorator

from review_by_tutor.models import Interview, TestAssignment, InterviewPreparation, InterviewTemplate, TestTemplate, \
    TestingInstruction
from review_by_tutor.utils.selection_stages import require_test_writes_enabled


@admin.register(Interview)
class InterviewNoteAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "created_at")
    list_filter = ("created_at",)
    search_fields = ("notes", "user__username", "author__username")


class TestAssignmentAdminForm(forms.ModelForm):
    class Meta:
        model = TestAssignment
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        user = cleaned_data.get("user")
        application = cleaned_data.get("selection_application")
        if application is None or application.selection_id is None:
            self.add_error("selection_application", "Выберите заявку на отбор.")
        elif user and application.user_id != user.pk:
            self.add_error("selection_application", "Заявка должна принадлежать кандидату.")
        return cleaned_data


@admin.register(TestAssignment)
class TestAssignmentAdmin(admin.ModelAdmin):
    form = TestAssignmentAdminForm
    list_display = (
        "title",
        "user",
        "status",
        "numeric_grade",
        "verbal_grade",
        "logical_grade",
        "assigned_by",
        "assigned_at",
        "due_at",
        "passed",
    )
    list_filter = ("status", "passed")
    search_fields = ("title", "user__username", "user__first_name", "user__last_name")
    autocomplete_fields = ("user", "assigned_by", "result_filled_by")
    readonly_fields = ("assigned_at", "result_filled_at", "completed_at")

    @method_decorator(require_test_writes_enabled)
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        return super().changeform_view(request, object_id, form_url, extra_context)


@admin.register(InterviewPreparation)
class InterviewPreparationAdmin(admin.ModelAdmin):
    list_display = ("title", "is_active", "updated_at")
    list_filter = ("is_active",)


@admin.register(InterviewTemplate)
class InterviewTemplateAdmin(admin.ModelAdmin):
    list_display = ("title", "is_active", "uploaded_at")
    list_filter = ("is_active",)
    search_fields = ("title",)


@admin.register(TestTemplate)
class TestTemplateAdmin(admin.ModelAdmin):
    list_display = ("title", "is_active", "created_at")


@admin.register(TestingInstruction)
class TestingInstructionAdmin(admin.ModelAdmin):
    list_display = ("title", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("title", "text", "url")
    ordering = ("-updated_at",)

    def has_add_permission(self, request):
        if TestingInstruction.objects.exists():
            return False
        return super().has_add_permission(request)
