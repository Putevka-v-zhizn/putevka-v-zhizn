import json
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
now = timezone.now()
open_seasons = list(Selection.objects.filter(
    direction__code__in=("talents", "main"), state=Selection.State.PUBLISHED,
    opens_at__lte=now, closes_at__gt=now,
).values("id", "academic_year"))
if open_seasons != [{"id": 1, "academic_year": "2026/2027"}]:
    raise SystemExit(f"QA must have exactly the requested season open: {json.dumps(open_seasons)}")

subject = Subject.objects.order_by("pk").first()
if subject is None:
    raise SystemExit("QA has no exam subject available for the application")

setup_test_environment(debug=settings.DEBUG)
email = f"qa.selection.smoke.{QA_RUN_ID}@example.invalid"
with patch("scholar_form.forms.wizard_done.send"), transaction.atomic():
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

print(json.dumps({
    "candidate": email, "user_id": candidate.pk, "profile_id": profile.pk,
    "application_id": application.pk, "selection_id": application.selection_id,
    "academic_year": "2026/2027", "applications_after_repeat": applications.count(),
}))
