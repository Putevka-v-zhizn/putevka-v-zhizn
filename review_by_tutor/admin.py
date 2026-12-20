from symtable import Class

from django.contrib import admin

from Putevka.utils.admin import SingleInstructionAdmin
from review_by_tutor.models import Interview, TestAssignment, InterviewPreparation, InterviewTemplate, TestTemplate, \
    TestingInstruction


@admin.register(Interview)
class InterviewNoteAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "created_at")
    list_filter = ("created_at",)
    search_fields = ("notes", "user__username", "author__username")


@admin.register(TestAssignment)
class TestAssignmentAdmin(admin.ModelAdmin):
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


admin.site.register(TestingInstruction, SingleInstructionAdmin)
