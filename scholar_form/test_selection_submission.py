from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import UserProgramPreferences
from my_study.models import Subject
from scholar_form.models import Selection, SelectionApplication, SelectionDirection, UserInfo


@override_settings(APPLICATION_SUBMISSIONS_OPEN=True)
class SelectionSubmissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        direction = SelectionDirection.objects.create(code="talents", name="Поддержи таланты")
        now = timezone.now()
        cls.selection = Selection.objects.create(
            direction=direction, academic_year="2026", state=Selection.State.PUBLISHED,
            opens_at=now - timedelta(days=1), closes_at=now + timedelta(days=1),
        )
        Selection.objects.create(
            direction=direction, academic_year="2027", state=Selection.State.PUBLISHED,
            opens_at=now + timedelta(days=2), closes_at=now + timedelta(days=3),
        )
        cls.user = get_user_model().objects.create_user("selection-candidate")
        UserProgramPreferences.objects.create(user=cls.user, main_enabled=True, active_program="main")
        cls.subject = Subject.objects.create(name="Математика")

    def setUp(self):
        self.client.force_login(self.user)
        self.apply_url = reverse("apply")
        self.steps = [
            {
                "first_name": "Иван", "last_name": "Иванов", "gender": "MAN", "birth_date": "2010-03-01",
                "region": "Томская область", "city": "Томск", "address": "Учебный адрес",
            },
            {
                "school_name": "Школа", "school_address": "Учебный адрес", "class_teacher": "Учитель",
                "next_year_class_digit": 10, "planned_exams": [self.subject.pk], "subject_grades": "5",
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

    def post_step(self, number):
        step = f"step{number}"
        return self.client.post(self.apply_url, {
            "application_wizard-current_step": step,
            **{f"{step}-{field}": value for field, value in self.steps[number - 1].items()},
        })

    def fill_draft(self):
        self.assertEqual(self.client.get(self.apply_url).status_code, 200)
        for number in range(1, 5):
            with self.subTest(step=number):
                response = self.post_step(number)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["wizard"]["steps"].current, f"step{number + 1}")

    def test_submit_retry_and_resubmit_use_the_same_application(self):
        self.fill_draft()
        self.assertFalse(SelectionApplication.objects.exists())
        self.assertRedirects(self.post_step(5), reverse("thank_you"))
        application = SelectionApplication.objects.get(user=self.user, selection=self.selection)
        self.assertEqual(UserInfo.objects.get(user=self.user).form_status, UserInfo.FormStatus.SUBMITTED)
        self.assertRedirects(self.post_step(5), reverse("thank_you"))
        self.assertEqual(SelectionApplication.objects.get(user=self.user).pk, application.pk)

        UserInfo.objects.filter(user=self.user).update(form_status=UserInfo.FormStatus.REVISION)
        self.fill_draft()
        self.steps[4]["achievements"] = "Доработанный учебный проект"
        self.assertRedirects(self.post_step(5), reverse("thank_you"))
        self.assertEqual(SelectionApplication.objects.get(user=self.user).pk, application.pk)
        profile = UserInfo.objects.get(user=self.user)
        self.assertEqual(profile.form_status, UserInfo.FormStatus.SUBMITTED)
        self.assertEqual(profile.achievements, "Доработанный учебный проект")

    def test_missing_selection_preserves_the_draft(self):
        Selection.objects.filter(pk=self.selection.pk).update(state=Selection.State.ARCHIVED)
        self.fill_draft()
        self.assertEqual(self.post_step(5).status_code, 200)
        profile = UserInfo.objects.get(user=self.user)
        self.assertEqual(profile.form_status, UserInfo.FormStatus.DRAFT)
        self.assertEqual(profile.achievements, "Учебный проект")
        self.assertFalse(SelectionApplication.objects.exists())
