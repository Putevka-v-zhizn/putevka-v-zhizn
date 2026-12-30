from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Notification, TelegramAccount, TelegramMessageTask, UserNotification
from core.telegram_tasks import claim_next_telegram_message, complete_telegram_message
from review_by_tutor.models import TestAssignment
from scholar_form.models import Selection, SelectionApplication, SelectionDirection, UserInfo
from scholar_form.services.selection_stages import application_url, transition_application


class SelectionStageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.staff = user_model.objects.create_user(username="stage-staff", is_staff=True)
        cls.candidate = user_model.objects.create_user(username="stage-candidate")
        direction = SelectionDirection.objects.create(code="talents", name="Talents")
        now = timezone.now()
        for season_id in (1, 2):
            selection = Selection.objects.create(
                pk=season_id, direction=direction, academic_year=str(2025 + season_id),
                opens_at=now, closes_at=now + timezone.timedelta(days=1),
            )
            application = SelectionApplication.objects.create(user=cls.candidate, selection=selection)
            if season_id == 1:
                cls.first = application
            else:
                cls.second = application

    def test_staff_transition_is_scoped_and_repeat_does_not_notify(self):
        self.client.force_login(self.staff)
        url = reverse("staff_scholar_action", args=[self.candidate.pk])
        payload = {
            "action": "change_selection_step",
            "application_id": self.second.pk,
            "selection_step": UserInfo.SelectionStep.TEST,
        }
        for _ in range(2):
            self.assertEqual(self.client.post(url, payload).status_code, 302)

        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.selection_step, UserInfo.SelectionStep.FORM)
        self.assertEqual(self.second.selection_step, UserInfo.SelectionStep.TEST)
        self.assertEqual(self.second.stage_events.count(), 1)
        notification = Notification.objects.get()
        action_path = application_url("candidate_testing_list", self.second)
        self.assertEqual(UserNotification.objects.get(notification=notification).recipient, self.candidate)
        self.assertIn(f"Отбор: {self.second.selection}", notification.message)
        self.assertTrue(notification.message.endswith(action_path))

        self.client.force_login(self.candidate)
        self.assertContains(self.client.get(reverse("notifications")), action_path)
        self.assertEqual(self.client.get(action_path).status_code, 200)
        self.assertRedirects(self.client.get(reverse("candidate_testing_list")), reverse("form_step_entry"))

        other = get_user_model().objects.create_user(username="other-candidate")
        self.client.force_login(other)
        self.assertEqual(self.client.get(action_path).status_code, 404)

    def test_assigning_test_opens_only_selected_application(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            f"{reverse('staff_testing_create')}?user_id={self.candidate.pk}",
            {
                "user": self.candidate.pk, "application_id": self.second.pk,
                "title": "Season two test", "status": TestAssignment.Status.ASSIGNED,
            },
        )
        self.assertEqual(response.status_code, 302)
        test = TestAssignment.objects.get(user=self.candidate)
        self.assertEqual(test.selection_application_id, self.second.pk)
        self.assertEqual(self.second.stage_events.count(), 1)
        self.assertRedirects(response, application_url(
            "staff_testing_list_for_user", self.second, user_id=self.candidate.pk,
        ))
        notification = Notification.objects.get()
        action_path = application_url("candidate_testing_list", self.second)
        self.assertTrue(notification.message.endswith(action_path))

        self.client.force_login(self.candidate)
        self.assertContains(self.client.get(action_path), test.title)
        transition_application(self.first, UserInfo.SelectionStep.TEST, self.staff)
        self.assertNotContains(self.client.get(reverse("candidate_testing_list")), test.title)
        self.assertEqual(
            self.client.post(reverse("test_assignment_complete", args=[test.pk])).status_code, 404,
        )

    def test_test_writes_pause_and_preserve_existing_result(self):
        transition_application(self.second, UserInfo.SelectionStep.TEST, self.staff)
        assignment = TestAssignment.objects.create(
            user=self.candidate, selection_application=self.second, title="Control test",
        )
        complete_url = application_url("test_assignment_complete", self.second, pk=assignment.pk)
        result_url = reverse("staff_testing_fill_result", args=[assignment.pk])
        call_command("selection_stage_transitions", "pause", stdout=StringIO())
        self.client.force_login(self.candidate)
        self.assertEqual(self.client.post(complete_url).status_code, 503)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(result_url).status_code, 503)
        assignment.refresh_from_db()
        self.assertEqual(assignment.status, TestAssignment.Status.ASSIGNED)

        call_command("selection_stage_transitions", "resume", stdout=StringIO())
        self.client.force_login(self.candidate)
        self.assertEqual(self.client.post(complete_url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertRedirects(
            self.client.post(result_url, {"result_text": "Reviewed", "passed": "on"}),
            application_url("staff_testing_list_for_user", self.second, user_id=self.candidate.pk),
        )
        self.client.force_login(self.candidate)
        self.assertEqual(self.client.post(complete_url).status_code, 302)
        assignment.refresh_from_db()
        self.assertEqual(assignment.result_filled_by, self.staff)
        self.assertEqual(assignment.result_text, "Reviewed")

    def test_binding_existing_assignments_preserves_identity_and_results(self):
        bind = import_module(
            "review_by_tutor.migrations.0005_bind_tests_to_first_selection",
        ).bind_tests_to_first_selection
        due_at = timezone.now()
        for application in (None, self.second):
            TestAssignment.objects.create(
                user=self.candidate, selection_application=application,
                title="Historical test", due_at=due_at, result_text="Existing result",
            )
        fields = ("pk", "due_at", "result_text")
        before = list(TestAssignment.objects.order_by("pk").values_list(*fields))
        bind(apps, SimpleNamespace(connection=connection))
        self.assertEqual(list(TestAssignment.objects.order_by("pk").values_list(*fields)), before)
        self.assertEqual(TestAssignment.objects.filter(selection_application=self.first).count(), 2)

    def test_pause_blocks_transitions_but_delivers_existing_notification(self):
        event = transition_application(self.second, UserInfo.SelectionStep.TEST, self.staff)
        delivery = UserNotification.objects.get(recipient=self.candidate)
        TelegramAccount.objects.create(user=self.candidate, telegram_id="123456")
        call_command("selection_stage_transitions", "pause", stdout=StringIO())

        self.client.force_login(self.staff)
        self.client.post(reverse("staff_scholar_action", args=[self.candidate.pk]), {
            "action": "change_selection_step", "application_id": self.second.pk,
            "selection_step": UserInfo.SelectionStep.ML,
        })
        self.assertEqual(self.second.stage_events.get(), event)

        from Shadows.notification_worker import process_batch

        with patch("Shadows.notification_worker.send_email_to_user") as email:
            self.assertEqual(process_batch(), 1)
            delivery.refresh_from_db()
            self.assertIsNotNone(delivery.tg_sent_at)
            self.assertIsNotNone(delivery.email_sent_at)
            self.assertIn(delivery.notification.message, email.call_args.kwargs["text"])

            task = claim_next_telegram_message("test", 60)
            self.assertEqual(task.chat_id, "123456")
            self.assertIn(delivery.notification.message, task.text)
            complete_telegram_message(task.pk, "test")

            call_command("selection_stage_transitions", "resume", stdout=StringIO())
            self.assertEqual(process_batch(), 0)
            email.assert_called_once()

        self.assertEqual(TelegramMessageTask.objects.count(), 1)
        self.second.refresh_from_db()
        self.assertEqual(self.second.selection_step, UserInfo.SelectionStep.TEST)
