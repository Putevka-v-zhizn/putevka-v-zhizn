import os
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, connections, models, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client, override_settings
from django.test.utils import setup_test_environment
from django.urls import reverse
from django.utils import timezone

from core.ai_tasks import complete_task
from core.models import AiTask, MotivationLetter, MotivationLetterRubricReview, RegistrationPersonalData
from scholar_form.models import Selection, SelectionApplication, SelectionDirection, UserInfo

assert not settings.DEBUG
assert connection.vendor == "postgresql"
assert ("core", "0009_motivation_letters_by_application") in MigrationRecorder(connection).applied_migrations()
assert not MotivationLetter.objects.filter(selection_application__isnull=False).exclude(
    user_id=models.F("selection_application__user_id")
).exists()
print("PostgreSQL and step 6 migration verified")

host = os.environ["STEP6_SMOKE_HOST"]
User = get_user_model()
suffix = uuid4().hex[:12]
setup_test_environment()
# The test client runs in the same process and shares the outer transaction.
# Its request and streaming-response hooks must keep this connection open.
with (
    override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"),
    patch.object(connections["default"], "close_if_unusable_or_obsolete"),
    transaction.atomic(),
):
    candidate = User.objects.create_user(username=f"step6-smoke-letter-{suffix}", email=f"step6-smoke-letter-{suffix}@example.test")
    staff = User.objects.create_user(username=f"step6-smoke-staff-{suffix}", is_staff=True)
    UserInfo.objects.create(user=candidate, selection_step=UserInfo.SelectionStep.ML)
    RegistrationPersonalData.objects.create(
        user=candidate, email=candidate.email, password=candidate.password,
        email_verified=True, phone_verified=True, current_step="finish",
    )
    now = timezone.now()
    selection = Selection.objects.filter(pk=SelectionApplication.SEASON_ID).first()
    if selection is None:
        direction = SelectionDirection.objects.create(code=f"step6-smoke-{suffix}", name="Release verification letter verification")
        selection = Selection.objects.create(
            pk=SelectionApplication.SEASON_ID, direction=direction, academic_year="2099",
            opens_at=now-timedelta(days=1), closes_at=now+timedelta(days=1),
        )
    application = SelectionApplication.objects.create(
        user=candidate, selection=selection, selection_step=UserInfo.SelectionStep.ML,
    )
    original = "Release verification original motivation letter"
    revised = "Release verification revised motivation letter"
    letter = MotivationLetter.objects.create(
        user=candidate, selection_application=application, letter_text=original,
        status=MotivationLetter.Status.SUBMITTED, admin_score=42, admin_rating="Release verification original assessment",
    )
    letter.versions.create(letter_text=original, submitted_at=letter.submitted_at)
    old_task = AiTask.objects.create(
        task_type=AiTask.Type.MOTIVATION_LETTER_REVIEW, source_app="core", source_model="motivationletter",
        source_object_id=letter.pk, source_version=f"submission:{letter.versions.get().pk}",
        payload={"letter_text": original}, status=AiTask.Status.PROCESSING, locked_by="step6-smoke-old",
    )
    staff_client = Client(HTTP_HOST=host)
    staff_client.force_login(staff)
    candidate_client = Client(HTTP_HOST=host)
    candidate_client.force_login(candidate)
    existing = MotivationLetter.objects.for_selection(SelectionApplication.SEASON_ID).filter(
        admin_score__isnull=False,
    ).exclude(letter_text="").exclude(pk=letter.pk).first()
    if existing is not None:
        existing_page = staff_client.get(
            reverse("staff_letter_detail", args=[existing.user_id]), secure=True,
        )
        assert existing_page.status_code == 200 and existing_page.context["letter"].pk == existing.pk
        print("Existing evaluated letter opened")
    query = f"?application_id={application.pk}"
    detail_url = reverse("staff_letter_detail", args=[candidate.pk]) + query
    download_url = reverse("staff_letter_download", args=[candidate.pk]) + query
    submit_url = reverse("motivation_letter") + query
    detail = staff_client.get(detail_url, secure=True)
    assert detail.status_code == 200 and b"Release verification original assessment" in detail.content, detail.status_code
    download = staff_client.get(download_url, secure=True)
    assert download.status_code == 200, download.status_code
    with ZipFile(BytesIO(b"".join(download.streaming_content))) as docx:
        assert original.encode() in docx.read("word/document.xml")
    download.close()
    bulk = staff_client.post(reverse("staff_letters_download_zip"), {"ids": [candidate.pk]}, secure=True)
    assert bulk.status_code == 200, bulk.status_code
    with ZipFile(BytesIO(b"".join(bulk.streaming_content))) as archive:
        assert len(archive.namelist()) == 1
        with ZipFile(BytesIO(archive.read(archive.namelist()[0]))) as docx:
            assert original.encode() in docx.read("word/document.xml")
    bulk.close()
    revision = staff_client.post(
        detail_url, {"action_revision": "1", "revision_comment": "Expand the Release verification letter."}, secure=True,
    )
    assert revision.status_code == 302, revision.status_code
    letter.refresh_from_db()
    assert letter.status == MotivationLetter.Status.REVISION and letter.admin_score == 42
    payload = {"submit": "1", "letter_text": revised}
    with override_settings(MOTIVATION_LETTERS_PAUSED=True):
        assert candidate_client.post(submit_url, payload, secure=True).status_code == 503
        assert staff_client.post(detail_url, {"admin_score": "43"}, secure=True).status_code == 503
    response = candidate_client.post(submit_url, payload, secure=True)
    if response.status_code != 302:
        form = response.context.get("form") if response.context else None
        raise AssertionError((response.status_code, form.errors.as_text() if form is not None else "no form"))
    letter.refresh_from_db()
    assert letter.status == MotivationLetter.Status.SUBMITTED and letter.letter_text == revised
    assert list(letter.versions.order_by("pk").values_list("letter_text", flat=True)) == [original, revised]
    current_task = AiTask.objects.get(
        task_type=AiTask.Type.MOTIVATION_LETTER_REVIEW, source_app="core", source_model="motivationletter",
        source_object_id=letter.pk, status=AiTask.Status.PENDING,
    )
    current_task.status = AiTask.Status.PROCESSING
    current_task.locked_by = "step6-smoke-current"
    current_task.save(update_fields=["status", "locked_by"])
    with override_settings(MOTIVATION_LETTERS_PAUSED=True):
        complete_task(old_task.pk, "step6-smoke-old", {"review": {"char_count": 1600, "current_preparation_score": "5"}})
        assert not MotivationLetterRubricReview.objects.filter(letter=letter).exists()
        complete_task(current_task.pk, "step6-smoke-current", {"review": {"char_count": 1600, "current_preparation_score": "10"}})
        assert MotivationLetterRubricReview.objects.get(letter=letter).total_score == 10
    detail = staff_client.get(detail_url, secure=True)
    assert detail.status_code == 200 and original.encode() in detail.content and revised.encode() in detail.content
    transaction.set_rollback(True)
assert not User.objects.filter(username=candidate.username).exists()
print("STEP6_QA_OK old assessment, DOCX and ZIP, revision, resubmission, history, pause, original letter AI update")
