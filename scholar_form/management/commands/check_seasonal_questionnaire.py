"""Verify the cutover on the deployed database without keeping the test user."""

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import Client
from django.urls import reverse

from core.models import UserProgramPreferences
from my_study.models import Subject
from scholar_form.forms import FORMS
from scholar_form.models import Selection, SelectionApplication, UserInfo


class Command(BaseCommand):
    help = "Check copied seasonal questionnaires and submit one control questionnaire twice."

    def add_arguments(self, parser):
        parser.add_argument("--host", required=True)

    def handle(self, *args, **options):
        season_id = SelectionApplication.SEASON_ID
        if not Selection.objects.filter(pk=season_id).exists():
            raise CommandError("Season 1 is missing.")
        season = SelectionApplication.objects.filter(selection_id=season_id)
        if SelectionApplication.objects.exclude(selection_id=season_id).exists():
            raise CommandError("Questionnaires exist outside season 1.")

        fields = {name for _, form in FORMS for name in form.Meta.fields} - {"planned_exams"}
        fields.update(("form_status", "revision_comment", "revision_requested_at"))
        profiles = UserInfo.objects.exclude(user_id=None).prefetch_related("planned_exams")
        samples = {
            "draft": profiles.filter(form_status="draft"),
            "submitted": profiles.filter(form_status__in=("submitted", "clarification", "approved", "rejected")),
            "revision": profiles.filter(form_status="revision"),
        }
        applications = {
            row.user_id: row for row in season.prefetch_related("planned_exams").iterator(chunk_size=500)
        }
        for label, candidates in samples.items():
            present = False
            matched = False
            for profile in candidates.iterator(chunk_size=500):
                present = True
                application = applications.get(profile.user_id)
                if application is None:
                    continue
                if any(getattr(profile, name) != getattr(application, name) for name in fields):
                    continue
                if {exam.pk for exam in profile.planned_exams.all()} != {
                    exam.pk for exam in application.planned_exams.all()
                }:
                    continue
                matched = True
                break
            if present and not matched:
                raise CommandError(f"No {label} sample matched legacy answers, consent, and status.")
            self.stdout.write(f"{label}: {'verified' if matched else 'no legacy sample'}")

        with transaction.atomic():
            self._check_submission(season, options["host"])
            transaction.set_rollback(True)
        self.stdout.write(self.style.SUCCESS("Two submissions used one application. Control records rolled back."))

    def _check_submission(self, season, host):
        user = get_user_model().objects.create_user(f"step3-check-{uuid4().hex}")
        UserProgramPreferences.objects.create(user=user, main_enabled=True, active_program="main")
        subject = Subject.objects.first() or Subject.objects.create(name="Control subject")
        UserInfo.objects.create(user=user)
        application = season.create(
            user=user, selection_id=SelectionApplication.SEASON_ID, form_status=UserInfo.FormStatus.SUBMITTED,
        )
        staff = get_user_model().objects.create_user(f"step3-staff-{uuid4().hex}", is_staff=True)
        client = Client(HTTP_HOST=host)
        client.force_login(staff)
        review_url = reverse("staff_profile_detail", args=[user.pk])
        response = client.post(
            review_url, {"action_revision": "1", "revision_comment": "Control check."}, secure=True,
        )
        application.refresh_from_db()
        if response.status_code != 302 or application.form_status != UserInfo.FormStatus.REVISION:
            raise CommandError(f"Staff revision failed: HTTP {response.status_code}, status {application.form_status}.")
        client.force_login(user)
        url = reverse("apply")
        steps = [
            {
                "first_name": "Иван", "last_name": "Иванов", "gender": "MAN", "birth_date": "2010-03-01",
                "region": "Томская область", "city": "Томск", "address": "Учебный адрес",
            },
            {
                "school_name": "Школа", "school_address": "Учебный адрес", "class_teacher": "Учитель",
                "next_year_class_digit": 10, "planned_exams": [subject.pk], "subject_grades": "5",
                "avg_grade_last_period": "4.5",
            },
            {
                "olympiad_plans": "Нет", "admission_path": "ЕГЭ",
                "target_universities": "ТГУ", "specializations": "Математика",
            },
            {
                "mother": "Есть", "father": "Есть", "siblings_count": 0, "siblings_info": "Нет",
                "family_size": 3, "income_per_member": "30000", "is_low_income": "Нет",
                "receives_subsidy": "Нет", "family_material_status": "3", "other_factors": "Нет",
                "has_pc_with_internet": "Да",
            },
            {
                "achievements": "Учебный проект", "preparation_plan": "Подготовка к ЕГЭ",
                "foundation_help": "Подготовка", "heard_about_program": "В школе",
                "willing_to_participate": "Да", "agree_program_conditions": "on",
                "agree_privacy_policy": "on", "agree_processing": "on", "agree_documents": "on",
            },
        ]
        if client.get(url, secure=True).status_code != 200:
            raise CommandError("Control questionnaire could not be opened.")
        for number, answers in enumerate(steps, start=1):
            step = f"step{number}"
            data = {
                "application_wizard-current_step": step,
                **{f"{step}-{name}": value for name, value in answers.items()},
            }
            response = client.post(url, data, secure=True)
            if number < len(steps) and response.status_code != 200:
                raise CommandError(f"Control questionnaire failed at step {number}: {response.status_code}.")
        for attempt in (response, client.post(url, data, secure=True)):
            if attempt.status_code != 302 or attempt.url != reverse("thank_you"):
                raise CommandError(f"Control submission failed: {attempt.status_code}.")
        application.refresh_from_db()
        if (
            season.filter(user=user).count() != 1
            or application.form_status != UserInfo.FormStatus.SUBMITTED
            or not all(getattr(application, name) for name in (
                "agree_program_conditions", "agree_privacy_policy", "agree_processing", "agree_documents",
            ))
            or not application.planned_exams.filter(pk=subject.pk).exists()
        ):
            raise CommandError("Control application was duplicated or lost submitted data.")
