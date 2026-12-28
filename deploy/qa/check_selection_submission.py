import json
from datetime import timedelta
from urllib.parse import urlsplit
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import Client
from django.test.utils import setup_test_environment
from django.urls import reverse
from django.utils import timezone

from core.models import RegistrationPersonalData, UserProgramPreferences
from my_study.models import Subject
from scholar_form.models import Selection, SelectionApplication, UserInfo
from scholar_form.test_selection_submission import SelectionSubmissionTests


if not settings.QA_ADMIN_DOMAIN or not settings.APPLICATION_SUBMISSIONS_OPEN:
    raise SystemExit("QA submissions must be enabled")
host = settings.QA_ADMIN_DOMAIN.removeprefix("admin.")
if host not in settings.ALLOWED_HOSTS:
    raise SystemExit("QA candidate host is missing from ALLOWED_HOSTS")
setup_test_environment(debug=settings.DEBUG)
email = f"qa.selection.smoke.{QA_RUN_ID}@example.invalid"
with patch("scholar_form.forms.wizard_done.send"), transaction.atomic():
    selection = Selection.objects.select_for_update().get(
        pk=1, academic_year="2026/2027", direction__code__in=("talents", "main"),
    )
    saved_window = {"state": selection.state, "opens_at": selection.opens_at, "closes_at": selection.closes_at}
    now = timezone.now()
    published = Selection.objects.filter(
        direction__code__in=("talents", "main"), state=Selection.State.PUBLISHED,
    )
    open_seasons = list(published.filter(opens_at__lte=now, closes_at__gt=now).values_list("pk", flat=True))
    if open_seasons and open_seasons != [selection.pk]:
        raise SystemExit(f"Unexpected open QA season IDs: {open_seasons}")
    temporary_window = not open_seasons
    if temporary_window:
        next_start = published.exclude(pk=selection.pk).filter(opens_at__gt=now).order_by("opens_at").first()
        closes_at = now + timedelta(minutes=5)
        if next_start:
            closes_at = min(closes_at, next_start.opens_at)
        Selection.objects.filter(pk=selection.pk).update(
            state=Selection.State.PUBLISHED, opens_at=now, closes_at=closes_at,
        )

    subject = Subject.objects.order_by("pk").first()
    temporary_subject = subject is None
    if temporary_subject:
        subject = Subject.objects.create(name="Математика (QA smoke)")

    candidate = get_user_model().objects.create_user(email, email=email)
    RegistrationPersonalData.objects.create(
        user=candidate, email=email, password=candidate.password,
        email_verified=True, phone_verified=True, current_step="finish",
    )
    UserProgramPreferences.objects.create(user=candidate, main_enabled=True, active_program="main")

    flow = SelectionSubmissionTests()
    flow.client = Client(HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="https")
    flow.user = candidate
    flow.subject = subject
    flow.setUp()
    flow.fill_draft()
    applications = SelectionApplication.objects.filter(user=candidate)
    assert not applications.exists()
    first = flow.post_step(5)
    assert first.status_code == 302 and urlsplit(first.url).path == reverse("thank_you")
    application = applications.get(selection_id=1)
    profile = UserInfo.objects.get(user=candidate, form_status=UserInfo.FormStatus.SUBMITTED)
    repeated = flow.post_step(5)
    assert repeated.status_code == 302 and urlsplit(repeated.url).path == reverse("thank_you")
    assert applications.get().pk == application.pk
    flow.client.logout()
    if temporary_subject:
        subject.delete()
    if temporary_window:
        Selection.objects.filter(pk=selection.pk).update(**saved_window)

print(json.dumps({
    "candidate": email, "user_id": candidate.pk, "profile_id": profile.pk,
    "application_id": application.pk, "selection_id": application.selection_id,
    "academic_year": "2026/2027", "applications_after_repeat": applications.count(),
    "season_window_restored": Selection.objects.filter(pk=selection.pk, **saved_window).exists(),
}))
