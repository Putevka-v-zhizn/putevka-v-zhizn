from io import StringIO
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from config import BASE_URL
from core.models import RegistrationPersonalData, UserNotification, UserProgramPreferences
from review_by_tutor.models import TestAssignment
from scholar_form.models import Selection, SelectionApplication, SelectionStageControl, UserInfo
from scholar_form.services.selection_stages import application_url
from Shadows.notification_worker import process_batch


def verify():
    host = urlsplit(BASE_URL).hostname
    assert host == "qa.putevka-v-zhizn.dmitrylem.ru" and settings.DEBUG
    step = UserInfo.SelectionStep
    season = Selection.objects.select_related("direction").get(pk=SelectionApplication.SEASON_ID)
    advanced_profiles = UserInfo.objects.filter(user_id__isnull=False, selection_step__in=step.values).exclude(
        selection_step=step.FORM,
    )
    matching = SelectionApplication.objects.filter(user_id=OuterRef("user_id"), selection=season).filter(
        selection_step=OuterRef("selection_step"),
    )
    changed = SelectionApplication.objects.filter(user_id=OuterRef("user_id"), selection=season, stage_events__isnull=False)
    assert not advanced_profiles.exclude(Exists(matching) | Exists(changed)).exists(), "Missing historical access"

    with transaction.atomic():
        assert not SelectionStageControl.lock().paused, "QA transitions were already paused"
        suffix = uuid4().hex[:12]
        user_model = get_user_model()
        staff_user = user_model.objects.create_user(username=f"qa.stage.staff.{suffix}@example.invalid", is_staff=True)
        candidate = user_model.objects.create_user(username=f"qa.stage.candidate.{suffix}@example.invalid")
        RegistrationPersonalData.objects.create(
            user=candidate, email=candidate.username, password=candidate.password,
            email_verified=True, phone_verified=True, current_step="finish",
        )
        UserProgramPreferences.objects.create(user=candidate, main_enabled=True, active_program="main")
        now = timezone.now()
        other_season = Selection.objects.create(
            direction=season.direction, academic_year="QA Stage 4",
            opens_at=now, closes_at=now + timezone.timedelta(hours=1),
        )
        first = SelectionApplication.objects.create(user=candidate, selection=season, selection_step=step.ML)
        other = SelectionApplication.objects.create(user=candidate, selection=other_season)
        public = Client(HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="https")
        admin = Client(HTTP_HOST=settings.QA_ADMIN_DOMAIN, HTTP_X_FORWARDED_PROTO="https")
        public.force_login(candidate)
        admin.force_login(staff_user)
        assert public.get(reverse("motivation_letter")).status_code == 200
        assert public.get(application_url("candidate_testing_list", other)).status_code == 302

        dossier = reverse("staff_scholar_action", args=[candidate.pk])
        payload = {"action": "change_selection_step", "application_id": other.pk, "selection_step": step.ML}
        for _ in range(2):
            assert admin.post(dossier, payload).status_code == 302
        assert other.stage_events.count() == 1
        deliveries = UserNotification.objects.filter(recipient=candidate)
        message = deliveries.get().notification.message
        link = application_url("motivation_letter", other)
        assert str(other_season) in message and message.endswith(link)
        rendered = public.get(reverse("notifications"))
        assert rendered.status_code == 200 and link in rendered.content.decode()
        assert public.get(link).status_code == 200
        first.refresh_from_db()
        assert first.selection_step == step.ML

        SelectionApplication.objects.filter(pk=other.pk).update(selection_step=step.FORM)
        assign = f"{reverse('staff_testing_create')}?user_id={candidate.pk}"
        assert admin.post(assign, {
            "user": candidate.pk, "application_id": other.pk,
            "title": "QA Stage 4 test", "status": TestAssignment.Status.ASSIGNED,
        }).status_code == 302
        test = TestAssignment.objects.get(user=candidate)
        assert test.selection_application_id == other.pk
        assert other.stage_events.count() == 2 and deliveries.count() == 2
        other.refresh_from_db()
        assert other.selection_step == step.TEST
        assert "QA Stage 4 test" in public.get(application_url("candidate_testing_list", other)).content.decode()
        assert "QA Stage 4 test" not in public.get(reverse("candidate_testing_list")).content.decode()

        call_command("selection_stage_transitions", "pause", stdout=StringIO())
        assert admin.post(dossier, payload).status_code == 302
        assert other.stage_events.count() == 2 and deliveries.count() == 2
        assert settings.EMAIL_HOST == "mailpit"
        with patch.object(UserNotification, "objects", deliveries):
            assert process_batch() == 2
            assert process_batch() == 0
        assert not deliveries.filter(email_sent_at__isnull=True).exists()
        with urlopen("http://mailpit:8025/mailpit/api/v1/messages", timeout=10) as inbox:
            assert candidate.username.encode() in inbox.read(), "QA notification not found in Mailpit"
        call_command("selection_stage_transitions", "resume", stdout=StringIO())
        assert not SelectionStageControl.objects.get(pk=1).paused
        transaction.set_rollback(True)

    assert not user_model.objects.filter(pk__in=[staff_user.pk, candidate.pk]).exists()
    print("QA_SELECTION_STAGES_OK")


verify()
