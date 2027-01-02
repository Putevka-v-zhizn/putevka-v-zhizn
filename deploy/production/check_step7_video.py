"""Verify the deployed step 7 using existing read access and synthetic control videos."""

import base64
import logging
import os
from datetime import timedelta
from uuid import uuid4

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client, override_settings
from django.test.utils import setup_test_environment
from django.urls import reverse
from django.utils import timezone

from core.models import RegistrationPersonalData
from scholar_form.models import ScholarVideo, ScholarVideoAsset, Selection, SelectionApplication, SelectionDirection, UserInfo

host = os.environ["STEP7_SMOKE_HOST"]
assert connection.vendor == "postgresql" and not settings.QA_PHONE_AUTO_APPROVE
assert ("scholar_form", "0014_scholar_video_local_paths") in MigrationRecorder(connection).applied_migrations()
assert not settings.SCHOLAR_VIDEO_WRITES_PAUSED

User = get_user_model()
suffix = uuid4().hex[:10]
setup_test_environment()
video_bytes = {name: base64.b64decode(value) for name, value in FIXTURES.items()}
assert settings.YANDEX_DISK_OAUTH_TOKEN, "Video storage is not configured"

with transaction.atomic():
    candidate = User.objects.create_user(
        username=f"prod-step7-video-{suffix}@example.test", email=f"prod-step7-video-{suffix}@example.test",
        first_name="Контроль", last_name="Step 7",
    )
    staff = User.objects.create_user(username=f"prod-step7-video-review-{suffix}", is_staff=True)
    UserInfo.objects.create(user=candidate, selection_step=UserInfo.SelectionStep.VIDEO)
    RegistrationPersonalData.objects.create(
        user=candidate, email=candidate.email, password=candidate.password,
        email_verified=True, phone_verified=True, current_step="finish",
    )
    direction, _ = SelectionDirection.objects.get_or_create(
        code="prod-step7-video-check", defaults={"name": "Контроль шага 7, видеовизитки"},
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
    control = ScholarVideo.objects.create(user=candidate, selection_application=first, score=4)
    other = ScholarVideo.objects.create(user=candidate, selection_application=second, score=2)

candidate_client = Client(HTTP_HOST=host)
candidate_client.force_login(candidate)
staff_client = Client(HTTP_HOST=host)
staff_client.force_login(staff)
query = f"?application_id={first.pk}"
page_url = reverse("my_video_page") + query
staff_url = reverse("staff_video_detail", args=[candidate.pk]) + query
def read_video_prefix(asset):
    response = staff_client.get(reverse("scholar_video_asset", args=[asset.pk]), secure=True)
    if response.status_code != 302:
        return b""
    if not asset.remote_path:
        with asset.video.file.storage.open(asset.local_path) as media:
            return media.read(64)
    with requests.get(response.url, headers={"Range": "bytes=0-63"}, stream=True, timeout=15) as download:
        if download.status_code in (200, 206):
            return download.raw.read(64)
    return b""


def verify_release():
    historic = ScholarVideoAsset.objects.filter(kind="video", video_id__lt=control.pk).exclude(
        video__user__username__startswith="prod-step7-video-",
    ).select_related("video")
    for candidates in (historic.exclude(remote_path=""), historic.filter(remote_path="").exclude(local_path="")):
        for asset in candidates.order_by("pk")[:8]:
            try:
                prefix = read_video_prefix(asset)
            except (OSError, requests.RequestException):
                continue
            if prefix:
                break
        else:
            continue
        break
    else:
        raise RuntimeError("Could not read a pre-release video")
    print("STEP7_OLD_VIDEO_OK", flush=True)
    handler = logging.StreamHandler()
    logging.getLogger("scholar_form.views").addHandler(handler)
    logging.getLogger("scholar_form.signals").addHandler(handler)
    handler.setLevel(logging.WARNING)

    def upload_video(color):
        payload = video_bytes[color]
        upload_id = uuid4().hex
        result = candidate_client.post(
            reverse("my_video_upload_init") + query,
            {"upload_id": upload_id, "video_file_name": "control.mp4",
             "video_content_type": "video/mp4", "video_size": len(payload)},
            secure=True,
        )
        assert result.status_code == 200, (color, "init", result.status_code)
        target = result.json()["upload_targets"]["video"]
        with requests.put(target["url"], data=payload, headers={"Content-Type": "video/mp4"}, timeout=30) as uploaded:
            assert uploaded.ok, (color, "storage", uploaded.status_code)
        result = candidate_client.post(
            reverse("my_video_upload_finalize") + query, {"upload_id": upload_id}, secure=True,
        )
        assert result.status_code == 200, (color, "finalize", result.status_code)
        control.refresh_from_db()
        assert f"/application-{first.pk}/" in control.yandex_disk_path
        page = candidate_client.get(page_url, secure=True)
        assert page.status_code == 200, page.status_code
        return page.context["video_download_url"]


    def verify_bytes(url, color):
        result = candidate_client.get(url, secure=True)
        assert result.status_code == 302, (color, result.status_code)
        with requests.get(result.url, timeout=30) as download:
            assert download.ok and download.content == video_bytes[color], color

    with override_settings(YANDEX_DISK_VIDEO_FOLDER="Путевка/Контроль шага 7"):
        first_url = upload_video("green")
        verify_bytes(first_url, "green")
        second_url = upload_video("red")
        assert first_url != second_url and control.assets.count() == 2
        verify_bytes(second_url, "red")
        verify_bytes(first_url, "green")
        assert read_video_prefix(asset) == prefix
    print("STEP7_REPLACEMENT_OK", flush=True)

    score = staff_client.post(staff_url, {"score": "8", "review": "Контроль шага 7"}, secure=True)
    assert score.status_code == 302, score.status_code
    control.refresh_from_db()
    other.refresh_from_db()
    assert control.score == 8 and other.score == 2 and not other.assets.exists()
    print(f"STEP7_PROD_OK applications={first.pk},{second.pk} score={control.score}", flush=True)


try:
    verify_release()
finally:
    User.objects.filter(pk__in=[staff.pk, candidate.pk]).update(is_active=False)
