"""Seed separate synthetic video applications and verify the deployed QA release."""

import base64
import os
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import uuid4

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client, override_settings
from django.test.utils import setup_test_environment
from django.urls import reverse
from django.utils import timezone

from core.models import RegistrationPersonalData
from scholar_form.models import ScholarVideo, Selection, SelectionApplication, SelectionDirection, UserInfo

host = urlsplit(os.environ["BASE_URL"]).hostname
assert host == "qa.putevka-v-zhizn.dmitrylem.ru"
assert settings.DEBUG and settings.QA_PHONE_AUTO_APPROVE and settings.EMAIL_HOST == "mailpit"
assert connection.vendor == "postgresql"
assert ("scholar_form", "0014_scholar_video_local_paths") in MigrationRecorder(connection).applied_migrations()
assert not settings.SCHOLAR_VIDEO_WRITES_PAUSED

User = get_user_model()
suffix = uuid4().hex[:10]
setup_test_environment()
video_bytes = {name: base64.b64decode(value) for name, value in FIXTURES.items()}
has_disk = bool(settings.YANDEX_DISK_OAUTH_TOKEN)

with transaction.atomic():
    candidate = User.objects.create_user(
        username=f"qa-video-{suffix}@example.test", email=f"qa-video-{suffix}@example.test",
        first_name="QA", last_name="Step 7",
    )
    staff = User.objects.create_user(username=f"qa-video-review-{suffix}", is_staff=True)
    UserInfo.objects.create(user=candidate, selection_step=UserInfo.SelectionStep.VIDEO)
    RegistrationPersonalData.objects.create(
        user=candidate, email=candidate.email, password=candidate.password,
        email_verified=True, phone_verified=True, current_step="finish",
    )
    direction, _ = SelectionDirection.objects.get_or_create(
        code="qa-step7-video", defaults={"name": "QA — шаг 7, видеовизитки"},
    )
    now = timezone.now()
    applications = []
    for year in ("2097", "2098"):
        selection, _ = Selection.objects.get_or_create(
            direction=direction, academic_year=year,
            defaults={"opens_at": now - timedelta(days=1), "closes_at": now + timedelta(days=7)},
        )
        applications.append(SelectionApplication.objects.create(
            user=candidate, selection=selection, selection_step=UserInfo.SelectionStep.VIDEO,
        ))
    first, second = applications
    original = ScholarVideo(user=candidate, selection_application=first, score=4, transcript_status="DONE")
    original.file.save("historical.mp4", ContentFile(video_bytes["blue"]))
    other = ScholarVideo(user=candidate, selection_application=second, score=2, transcript_status="DONE")
    other.file.save("other-application.mp4", ContentFile(video_bytes["blue"]))

candidate_client = Client(HTTP_HOST=host)
candidate_client.force_login(candidate)
staff_client = Client(HTTP_HOST=f"admin.{host}")
staff_client.force_login(staff)
query = f"?application_id={first.pk}"
page_url = reverse("my_video_page") + query
staff_url = reverse("staff_video_detail", args=[candidate.pk]) + query
historical_path = original.file.name
page = candidate_client.get(page_url, secure=True)
assert page.status_code == 200, page.status_code
historical_url = page.context["video_download_url"]
assert historical_url

def verify_historical_file():
    response = candidate_client.get(historical_url, secure=True)
    assert response.status_code == 302 and response.url.endswith(historical_path), response.status_code
    with original.file.storage.open(historical_path) as media:
        assert media.read() == video_bytes["blue"]

verify_historical_file()
if has_disk:
    with override_settings(YANDEX_DISK_VIDEO_FOLDER="QA/Step 7 video"):
        for color in ("green", "red"):
            payload = video_bytes[color]
            upload_id = uuid4().hex
            result = candidate_client.post(
                reverse("my_video_upload_init") + query,
                {"upload_id": upload_id, "video_file_name": "control.mp4",
                 "video_content_type": "video/mp4", "video_size": len(payload)},
                secure=True,
            )
            assert result.status_code == 200, (color, "init", result.status_code)
            upload = result.json()["upload_targets"]["video"]
            uploaded = requests.put(upload["url"], data=payload, headers={"Content-Type": "video/mp4"}, timeout=30)
            assert uploaded.ok, (color, "storage", uploaded.status_code)
            result = candidate_client.post(
                reverse("my_video_upload_finalize") + query,
                {"upload_id": upload_id}, secure=True,
            )
            assert result.status_code == 200, (color, "finalize", result.status_code)
    original.refresh_from_db()
    assert original.assets.count() == 3 and f"/application-{first.pk}/" in original.yandex_disk_path
    current_url = candidate_client.get(page_url, secure=True).context["video_download_url"]
    response = candidate_client.get(current_url, secure=True)
    assert response.status_code == 302
    downloaded = requests.get(response.url, timeout=30)
    assert downloaded.ok and downloaded.content == video_bytes["red"]
    verify_historical_file()

score = staff_client.post(staff_url, {"score": "8", "review": "QA step 7 verified"}, secure=True)
assert score.status_code == 302, score.status_code
original.refresh_from_db()
other.refresh_from_db()
assert original.score == 8 and other.score == 2 and other.assets.count() == 1
with override_settings(SCHOLAR_VIDEO_WRITES_PAUSED=True):
    assert candidate_client.post(reverse("my_video_upload_init") + query, {}, secure=True).status_code == 503
    assert staff_client.post(staff_url, {"score": "9"}, secure=True).status_code == 503
    verify_historical_file()
print(f"STEP7_QA_OK candidate={candidate.username} applications={first.pk},{second.pk} uploads={has_disk}")
print(f"STEP7_QA_REVIEW https://admin.{host}{staff_url}")
