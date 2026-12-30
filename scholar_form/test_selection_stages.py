from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Notification, TelegramMessageTask, UserNotification
from core.telegram_tasks import claim_next_telegram_message, complete_telegram_message, enqueue_user_message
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
        event = self.second.stage_events.get()
        notification = Notification.objects.get(selection_event=event)
        self.assertEqual(UserNotification.objects.get(notification=notification).recipient, self.candidate)
        self.assertEqual(notification.action_path, application_url("candidate_testing_list", self.second))

        self.client.force_login(self.candidate)
        self.assertContains(self.client.get(reverse("notifications")), notification.action_path)
        self.assertEqual(self.client.get(notification.action_path).status_code, 200)
        self.assertRedirects(self.client.get(reverse("candidate_testing_list")), reverse("form_step_entry"))

        other = get_user_model().objects.create_user(username="other-candidate")
        self.client.force_login(other)
        self.assertEqual(self.client.get(notification.action_path).status_code, 404)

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
        notification = Notification.objects.get(selection_event=self.second.stage_events.get())
        self.assertEqual(Notification.objects.filter(selection_application=self.second).count(), 1)

        self.client.force_login(self.candidate)
        self.assertContains(self.client.get(notification.action_path), test.title)
        transition_application(self.first, UserInfo.SelectionStep.TEST, self.staff)
        self.assertNotContains(self.client.get(reverse("candidate_testing_list")), test.title)
        self.assertEqual(
            self.client.post(reverse("test_assignment_complete", args=[test.pk])).status_code, 404,
        )

    def test_pause_cancels_pending_delivery_and_preserves_history(self):
        event = transition_application(self.second, UserInfo.SelectionStep.TEST, self.staff)
        delivery = UserNotification.objects.get(notification__selection_event=event)
        task = enqueue_user_message(1, "Selection", selection_notification=delivery)
        generic = enqueue_user_message(1, "Regular")
        call_command("selection_stage_delivery", "pause", stdout=StringIO())
        task.refresh_from_db()
        delivery.refresh_from_db()
        self.assertEqual(task.status, TelegramMessageTask.Status.CANCELLED)
        self.assertIsNotNone(delivery.cancelled_at)
        self.assertEqual(claim_next_telegram_message("test", 60).pk, generic.pk)

        self.client.force_login(self.staff)
        self.client.post(reverse("staff_scholar_action", args=[self.candidate.pk]), {
            "action": "change_selection_step", "application_id": self.second.pk,
            "selection_step": UserInfo.SelectionStep.ML,
        })
        self.assertEqual(self.second.stage_events.get(), event)

        call_command("selection_stage_delivery", "resume", stdout=StringIO())
        self.assertIsNone(claim_next_telegram_message("test", 60))
        with patch("Shadows.notification_worker.send_email_to_user") as email:
            from Shadows.notification_worker import process_batch

            self.assertEqual(process_batch(), 0)
            email.assert_not_called()
        self.second.refresh_from_db()
        self.assertEqual(self.second.selection_step, UserInfo.SelectionStep.TEST)

    def test_resume_waits_for_in_flight_telegram_delivery(self):
        event = transition_application(self.second, UserInfo.SelectionStep.TEST, self.staff)
        delivery = UserNotification.objects.get(notification__selection_event=event)
        task = enqueue_user_message(1, "Selection", selection_notification=delivery)
        self.assertEqual(claim_next_telegram_message("test", 60).pk, task.pk)
        call_command("selection_stage_delivery", "pause", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("selection_stage_delivery", "resume", stdout=StringIO())
        complete_telegram_message(task.pk, "test")
        call_command("selection_stage_delivery", "resume", stdout=StringIO())
        self.assertIsNone(claim_next_telegram_message("test", 60))
