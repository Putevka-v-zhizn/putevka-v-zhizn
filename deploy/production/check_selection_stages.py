import os
from urllib.parse import urlsplit
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.test import Client
from django.urls import reverse

from core.models import RegistrationPersonalData, UserNotification, UserProgramPreferences
from review_by_tutor.models import TestAssignment
from scholar_form.models import Selection, SelectionApplication, SelectionStageControl, UserInfo
from scholar_form.services.selection_stages import application_url


def verify():
    assert not settings.DEBUG
    host = os.environ["VERIFY_HOST"]
    step = UserInfo.SelectionStep
    season = Selection.objects.get(pk=SelectionApplication.SEASON_ID)
    advanced_profiles = UserInfo.objects.filter(user_id__isnull=False, selection_step__in=step.values).exclude(
        selection_step=step.FORM,
    )
    matching = SelectionApplication.objects.filter(
        user_id=OuterRef("user_id"), selection=season, selection_step=OuterRef("selection_step"),
    )
    moved = SelectionApplication.objects.filter(
        user_id=OuterRef("user_id"), selection=season, stage_events__isnull=False,
    )
    assert not advanced_profiles.exclude(Exists(matching) | Exists(moved)).exists(), "Missing historical access"
    print(f"historical_advanced_profiles={advanced_profiles.count()}")

    with transaction.atomic():
        assert not SelectionStageControl.lock().paused
        user_model = get_user_model()
        suffix = uuid4().hex[:12]
        staff_user = user_model.objects.create_user(username=f"release4.staff.{suffix}@example.invalid", is_staff=True)
        candidate = user_model.objects.create_user(username=f"release4.candidate.{suffix}@example.invalid")
        RegistrationPersonalData.objects.create(
            user=candidate, email=candidate.username, password=candidate.password,
            email_verified=True, phone_verified=True, current_step="finish",
        )
        UserProgramPreferences.objects.create(user=candidate, main_enabled=True, active_program="main")
        application = SelectionApplication.objects.create(user=candidate, selection=season)
        public = Client(HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="https")
        admin = Client(HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="https")
        public.force_login(candidate)
        admin.force_login(staff_user)

        assert public.get(reverse("candidate_testing_list")).status_code == 302
        url = reverse("staff_scholar_action", args=[candidate.pk])
        payload = {"action": "change_selection_step", "application_id": application.pk, "selection_step": step.ML}
        assert admin.post(url, payload).status_code == 302
        assert admin.post(url, payload).status_code == 302
        assert application.stage_events.count() == 1
        notification = UserNotification.objects.get(recipient=candidate).notification
        link = application_url("motivation_letter", application)
        assert str(season) in notification.message and notification.message.endswith(link)
        rendered = public.get(reverse("notifications"))
        assert rendered.status_code == 200 and link in rendered.content.decode()
        message_url = urlsplit(notification.message.rsplit("Ссылка: ", 1)[1])
        assert public.get(f"{message_url.path}?{message_url.query}").status_code == 200
        assert public.get(application_url("candidate_testing_list", application)).status_code == 200
        print("manual_transition_events=1 manual_transition_notifications=1 notification_link_status=200")

        SelectionApplication.objects.filter(pk=application.pk).update(selection_step=step.FORM)
        assign = f"{reverse('staff_testing_create')}?user_id={candidate.pk}"
        assert admin.post(assign, {
            "user": candidate.pk, "application_id": application.pk,
            "title": "Release check test", "status": TestAssignment.Status.ASSIGNED,
        }).status_code == 302
        application.refresh_from_db()
        assert application.selection_step == step.TEST and application.stage_events.count() == 2
        assert UserNotification.objects.filter(recipient=candidate).count() == 2
        assert "Release check test" in public.get(application_url("candidate_testing_list", application)).content.decode()
        print("assign_test_events=1 assign_test_notifications=1 testing_status=200")
        transaction.set_rollback(True)

    assert not user_model.objects.filter(pk__in=[staff_user.pk, candidate.pk]).exists()
    print("PRODUCTION_SELECTION_STAGES_OK")


verify()
