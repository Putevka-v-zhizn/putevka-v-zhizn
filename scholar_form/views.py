import logging
import mimetypes
import time
import uuid
from pathlib import Path

import config
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core.decorators import ensure_registration_gate
from core.models import TelegramAccount
from review_by_tutor.models import TestAssignment
from review_by_tutor.utils.selection_stages import require_selection_step, require_test_writes_enabled
from scholar_form.forms import ScholarVideoForm, UserPersonalDataForm, UserProfileForm
from scholar_form.models import ScholarVideo, ScholarVideoAsset, SelectionApplication, UserInfo, UserPersonalData, VideoInstruction
from scholar_form.services.selection_stages import application_url
from scholar_form.services.yandex_disk import (
    YandexDiskError,
    build_schedule_disk_path,
    build_video_disk_path,
    delete_resource,
    get_download_url,
    get_upload_url,
    resource_exists,
    upload_file_to_yandex_disk,
)

logger = logging.getLogger(__name__)

VIDEO_WRITES_PAUSED_MESSAGE = "Загрузка и оценка видеовизиток временно приостановлены."
UPLOAD_STATUS_TTL_SECONDS = 60 * 60
VIDEO_MAX_SIZE = 200 * 1024 * 1024
SCHEDULE_MAX_SIZE = 20 * 1024 * 1024
VIDEO_ALLOWED_TYPES = {"video/mp4", "video/webm", "video/quicktime", "video/x-quicktime"}
VIDEO_ALLOWED_EXT = {".mp4", ".webm", ".mov"}
SCHEDULE_ALLOWED_TYPES = {
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
SCHEDULE_ALLOWED_EXT = {".pdf", ".doc", ".docx"}


def _upload_status_key(application_id, upload_id):
    return f"scholar-video-upload:application:{application_id}:{upload_id}"


def _pending_upload_key(application_id, upload_id):
    return f"scholar-video-pending:application:{application_id}:{upload_id}"


def _set_upload_status(application_id, upload_id, *, state, message, percent=None, asset=None):
    if not upload_id:
        return

    payload = {
        "state": state,
        "message": message,
        "percent": percent,
        "asset": asset or "",
        "updated_at": timezone.now().isoformat(),
    }
    cache.set(_upload_status_key(application_id, upload_id), payload, UPLOAD_STATUS_TTL_SECONDS)


def _get_upload_status_payload(application_id, upload_id):
    if not upload_id:
        return None
    return cache.get(_upload_status_key(application_id, upload_id))


def _store_pending_upload(application_id, upload_id, payload):
    if upload_id:
        cache.set(_pending_upload_key(application_id, upload_id), payload, UPLOAD_STATUS_TTL_SECONDS)


def _get_pending_upload(application_id, upload_id):
    if not upload_id:
        return None
    return cache.get(_pending_upload_key(application_id, upload_id))


def _clear_pending_upload(application_id, upload_id):
    if upload_id:
        cache.delete(_pending_upload_key(application_id, upload_id))


def _resolve_file_url(remote_path, local_field):
    if remote_path:
        try:
            return get_download_url(remote_path)
        except YandexDiskError as exc:
            logger.warning("Failed to get Yandex Disk download url for %s: %s", remote_path, exc)
            return None
        except Exception:
            logger.exception("Unexpected error while resolving Yandex Disk download url for %s", remote_path)
            return None

    local_name = getattr(local_field, "name", "") or ""
    if local_name:
        return local_field.url

    return None


def _guess_mime(name):
    if not name:
        return None
    mime, _ = mimetypes.guess_type(name)
    return mime


def _video_asset_url(video, kind, remote_path, local_file):
    if video.pk and (remote_path or local_file):
        asset_id = video.assets.filter(
            kind=kind, remote_path=remote_path, local_path=local_file.name or "",
        ).values_list("pk", flat=True).first()
        if asset_id:
            return reverse("scholar_video_asset", args=[asset_id])
    return _resolve_file_url(remote_path, local_file)


@login_required
@require_GET
def scholar_video_asset(request, asset_id):
    assets = ScholarVideoAsset.objects.select_related("video")
    if not request.user.is_staff:
        assets = assets.filter(video__user=request.user)
    asset = get_object_or_404(assets, pk=asset_id)
    field = asset.video.file if asset.kind == ScholarVideoAsset.Kind.VIDEO else asset.video.schedule_file
    field.name = asset.local_path
    url = _resolve_file_url(asset.remote_path, field)
    if not url:
        return HttpResponse("Файл временно недоступен.", status=502)
    response = redirect(url)
    response["Cache-Control"] = "private, no-store"
    return response


def build_video_asset_context(video):
    if not video:
        return {
            "video_download_url": None,
            "schedule_download_url": None,
            "video_name": "",
            "schedule_name": "",
            "video_mime": None,
        }

    try:
        video_name = video.video_storage_name
        schedule_name = video.schedule_storage_name

        video_download_url = _video_asset_url(
            video, ScholarVideoAsset.Kind.VIDEO, video.yandex_disk_path, video.file,
        )
        schedule_download_url = _video_asset_url(
            video, ScholarVideoAsset.Kind.SCHEDULE, video.schedule_yandex_disk_path, video.schedule_file,
        )
    except Exception:
        logger.exception("Failed to build video asset context for scholar_video_id=%s", getattr(video, "pk", None))
        return {
            "video_download_url": None,
            "schedule_download_url": None,
            "video_name": "",
            "schedule_name": "",
            "video_mime": None,
        }

    return {
        "video_download_url": video_download_url,
        "schedule_download_url": schedule_download_url,
        "video_name": video_name,
        "schedule_name": schedule_name,
        "video_mime": _guess_mime(video_name),
    }


def _form_error_payload(form):
    payload = {}

    for field_name, errors in form.errors.items():
        if field_name == "__all__":
            payload["non_field_errors"] = list(errors)
        else:
            payload[field_name] = list(errors)

    return payload


def _normalize_upload_content_type(content_type):
    return (content_type or "").split(";", 1)[0].strip().lower()


def _validate_direct_upload_meta(*, file_name, content_type, size, allowed_types, allowed_ext, max_size, type_message, size_message):
    normalized_name = (file_name or "").strip()
    normalized_type = _normalize_upload_content_type(content_type)
    ext = Path(normalized_name).suffix.lower()

    if not normalized_name:
        raise ValueError("Не передано имя файла.")
    if normalized_type not in allowed_types and ext not in allowed_ext:
        raise ValueError(type_message)
    if int(size or 0) <= 0:
        raise ValueError("Файл пустой или размер не определен.")
    if int(size) > max_size:
        raise ValueError(size_message)

    return {
        "name": normalized_name,
        "content_type": normalized_type or "application/octet-stream",
        "size": int(size),
    }


def _make_upload_retry_callback(*, application_id, upload_id, asset):
    return lambda next_attempt, total_attempts, message: _set_upload_status(
        application_id,
        upload_id,
        state="retrying",
        message=message,
        percent=None,
        asset=asset,
    )


def _rollback_uploaded_assets(uploaded_assets, *, application_id, user_id, upload_id):
    for item in reversed(uploaded_assets):
        new_path = item.get("new_path") or ""
        asset = item.get("asset") or ""
        if not new_path:
            continue

        _set_upload_status(
            application_id,
            upload_id,
            state="rollback",
            message="Откатываем загруженные файлы после ошибки",
            percent=None,
            asset=asset,
        )
        try:
            logger.warning(
                "Rolling back uploaded scholar asset user_id=%s upload_id=%s asset=%s disk_path=%s",
                user_id,
                upload_id,
                asset,
                new_path,
            )
            delete_resource(
                new_path,
                log_context={"user_id": user_id, "upload_id": upload_id, "asset": asset, "disk_path": new_path},
            )
        except YandexDiskError as exc:
            logger.warning(
                "Failed to roll back scholar asset user_id=%s upload_id=%s asset=%s disk_path=%s error=%s",
                user_id,
                upload_id,
                asset,
                new_path,
                exc,
            )
        else:
            logger.info(
                "Rolled back scholar asset user_id=%s upload_id=%s asset=%s disk_path=%s",
                user_id,
                upload_id,
                asset,
                new_path,
            )


def _upload_scholar_video_assets(obj, form, *, upload_id=""):
    uploaded_video = form.cleaned_data.get("file")
    uploaded_schedule = form.cleaned_data.get("schedule_file")
    previous_video_path = obj.yandex_disk_path
    previous_schedule_path = obj.schedule_yandex_disk_path
    previous_video_uploaded_at = obj.yandex_disk_uploaded_at
    previous_schedule_uploaded_at = obj.schedule_yandex_disk_uploaded_at
    previous_video_error = obj.yandex_disk_error
    previous_schedule_error = obj.schedule_yandex_disk_error
    uploaded_assets = []

    try:
        if uploaded_video:
            disk_path = build_video_disk_path(
                obj.user, uploaded_video.name, uuid.uuid4().hex, application_id=obj.selection_application_id,
            )
            logger.info(
                "Uploading scholar video asset user_id=%s upload_id=%s asset=video file_name=%s size=%s disk_path=%s",
                obj.user_id,
                upload_id,
                uploaded_video.name,
                getattr(uploaded_video, "size", None),
                disk_path,
            )
            _set_upload_status(
                obj.selection_application_id,
                upload_id,
                state="uploading_to_yandex",
                message="Сервер загружает видео на Яндекс Диск",
                percent=0,
                asset="video",
            )
            upload_file_to_yandex_disk(
                uploaded_file=uploaded_video,
                disk_path=disk_path,
                progress_callback=lambda sent, total: _set_upload_status(
                    obj.selection_application_id,
                    upload_id,
                    state="uploading_to_yandex",
                    message="Сервер загружает видео на Яндекс Диск",
                    percent=round((sent / total) * 100) if total else None,
                    asset="video",
                ),
                log_context={
                    "user_id": obj.user_id,
                    "upload_id": upload_id,
                    "asset": "video",
                },
                retry_callback=_make_upload_retry_callback(
                    application_id=obj.selection_application_id, upload_id=upload_id, asset="video",
                ),
            )
            obj.file = None
            obj.yandex_disk_path = disk_path
            obj.yandex_disk_uploaded_at = timezone.now()
            obj.yandex_disk_error = ""
            obj.reset_transcription()
            uploaded_assets.append(
                {
                    "asset": "video",
                    "new_path": disk_path,
                }
            )
            logger.info(
                "Scholar video asset uploaded user_id=%s upload_id=%s asset=video disk_path=%s",
                obj.user_id,
                upload_id,
                disk_path,
            )

        if uploaded_schedule:
            disk_path = build_schedule_disk_path(
                obj.user, uploaded_schedule.name, uuid.uuid4().hex, application_id=obj.selection_application_id,
            )
            logger.info(
                "Uploading scholar video asset user_id=%s upload_id=%s asset=schedule file_name=%s size=%s disk_path=%s",
                obj.user_id,
                upload_id,
                uploaded_schedule.name,
                getattr(uploaded_schedule, "size", None),
                disk_path,
            )
            _set_upload_status(
                obj.selection_application_id,
                upload_id,
                state="uploading_to_yandex",
                message="Сервер загружает график на Яндекс Диск",
                percent=0,
                asset="schedule",
            )
            upload_file_to_yandex_disk(
                uploaded_file=uploaded_schedule,
                disk_path=disk_path,
                progress_callback=lambda sent, total: _set_upload_status(
                    obj.selection_application_id,
                    upload_id,
                    state="uploading_to_yandex",
                    message="Сервер загружает график на Яндекс Диск",
                    percent=round((sent / total) * 100) if total else None,
                    asset="schedule",
                ),
                log_context={
                    "user_id": obj.user_id,
                    "upload_id": upload_id,
                    "asset": "schedule",
                },
                retry_callback=_make_upload_retry_callback(
                    application_id=obj.selection_application_id, upload_id=upload_id, asset="schedule",
                ),
            )
            obj.schedule_file = None
            obj.schedule_yandex_disk_path = disk_path
            obj.schedule_yandex_disk_uploaded_at = timezone.now()
            obj.schedule_yandex_disk_error = ""
            uploaded_assets.append(
                {
                    "asset": "schedule",
                    "new_path": disk_path,
                }
            )
            logger.info(
                "Scholar video asset uploaded user_id=%s upload_id=%s asset=schedule disk_path=%s",
                obj.user_id,
                upload_id,
                disk_path,
            )
    except Exception:
        _rollback_uploaded_assets(
            uploaded_assets, application_id=obj.selection_application_id, user_id=obj.user_id, upload_id=upload_id,
        )
        obj.yandex_disk_path = previous_video_path
        obj.schedule_yandex_disk_path = previous_schedule_path
        obj.yandex_disk_uploaded_at = previous_video_uploaded_at
        obj.schedule_yandex_disk_uploaded_at = previous_schedule_uploaded_at
        obj.yandex_disk_error = previous_video_error
        obj.schedule_yandex_disk_error = previous_schedule_error
        raise

    return uploaded_assets


@login_required
@ensure_registration_gate("protected")
def personal_info(request):
    profile, _ = UserInfo.objects.get_or_create(user=request.user)
    personal_data, _ = UserPersonalData.objects.get_or_create(user=request.user)
    telegram_account, _ = TelegramAccount.objects.get_or_create(user=request.user)

    telegram_bot_link = None
    if not telegram_account.telegram_id:
        if not telegram_account.activation_token:
            telegram_account.activation_token = uuid.uuid4()
            telegram_account.save(update_fields=["activation_token"])
        telegram_bot_link = f"https://t.me/{config.TG_BOT_USERS_USERNAME}?start=activate_{telegram_account.activation_token}"

    planned_exams_qs = profile.planned_exams.all()
    planned_exams_labels = [str(x) for x in planned_exams_qs]

    if request.method == "POST":
        form_type = request.POST.get("form_type", "personal_data")
        if form_type == "avatar":
            profile_form = UserProfileForm(request.POST, request.FILES, instance=profile)
            if profile_form.is_valid():
                profile_form.save()
            return redirect("personal_info")
        elif personal_data.accepted_at:
            return redirect("personal_info")
        else:
            profile_form = UserProfileForm(request.POST, request.FILES, instance=profile)
            personal_form = UserPersonalDataForm(request.POST, request.FILES, instance=personal_data)

            if profile_form.is_valid() and personal_form.is_valid():
                profile_form.save()
                personal_data = personal_form.save(commit=False)
                personal_data.submitted_by_user_at = timezone.now()
                personal_data.save()
                return redirect("personal_info")
    else:
        profile_form = UserProfileForm(instance=profile)
        personal_form = UserPersonalDataForm(instance=personal_data)

    return render(
        request,
        "personal_info.html",
        {
            "form": profile_form,
            "personal_form": personal_form,
            "active": "personal_info",
            "profile": profile,
            "telegram_account": telegram_account,
            "telegram_bot_link": telegram_bot_link,
            "planned_exams_labels": planned_exams_labels,
            "personal_data_accepted": bool(personal_data.accepted_at),
        },
    )


@login_required
@ensure_registration_gate("protected")
@require_selection_step(UserInfo.SelectionStep.VIDEO)
@require_POST
@transaction.atomic
def my_video_upload_init(request):
    if settings.SCHOLAR_VIDEO_WRITES_PAUSED:
        return JsonResponse({"ok": False, "error": VIDEO_WRITES_PAUSED_MESSAGE}, status=503)
    application = request.selection_application
    SelectionApplication.objects.select_for_update().get(pk=application.pk)
    upload_id = (request.POST.get("upload_id", "") or "").strip()[:128]
    if not upload_id:
        return JsonResponse({"ok": False, "error": "upload_id is required"}, status=400)

    if _get_pending_upload(application.pk, upload_id):
        return JsonResponse({"ok": False, "error": "Загрузка уже начата."}, status=409)

    try:
        video_meta = None
        schedule_meta = None

        if request.POST.get("video_file_name"):
            video_meta = _validate_direct_upload_meta(
                file_name=request.POST.get("video_file_name"),
                content_type=request.POST.get("video_content_type"),
                size=request.POST.get("video_size"),
                allowed_types=VIDEO_ALLOWED_TYPES,
                allowed_ext=VIDEO_ALLOWED_EXT,
                max_size=VIDEO_MAX_SIZE,
                type_message="Видео должно быть в формате MP4, WebM или MOV.",
                size_message="Видео не должно превышать 200 МБ.",
            )

        if request.POST.get("schedule_file_name"):
            schedule_meta = _validate_direct_upload_meta(
                file_name=request.POST.get("schedule_file_name"),
                content_type=request.POST.get("schedule_content_type"),
                size=request.POST.get("schedule_size"),
                allowed_types=SCHEDULE_ALLOWED_TYPES,
                allowed_ext=SCHEDULE_ALLOWED_EXT,
                max_size=SCHEDULE_MAX_SIZE,
                type_message="График должен быть в формате PDF, DOC или DOCX.",
                size_message="Файл графика не должен превышать 20 МБ.",
            )
    except ValueError as exc:
        _set_upload_status(application.pk, upload_id, state="error", message=str(exc))
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    upload_targets = {}
    pending_payload = {
        "created_at": timezone.now().isoformat(),
        "video_path": "",
        "schedule_path": "",
    }
    suffix = uuid.uuid4().hex

    try:
        _set_upload_status(
            application.pk,
            upload_id,
            state="preparing",
            message="Подготавливаем прямую загрузку в Яндекс Диск",
            percent=0,
        )

        if video_meta:
            disk_path = build_video_disk_path(request.user, video_meta["name"], unique_suffix=suffix, application_id=application.pk)
            upload_targets["video"] = {
                "url": get_upload_url(
                    disk_path,
                    log_context={"user_id": request.user.pk, "upload_id": upload_id, "asset": "video"},
                ),
                "content_type": video_meta["content_type"],
                "path": disk_path,
            }
            pending_payload["video_path"] = disk_path

        if schedule_meta:
            disk_path = build_schedule_disk_path(request.user, schedule_meta["name"], unique_suffix=suffix, application_id=application.pk)
            upload_targets["schedule"] = {
                "url": get_upload_url(
                    disk_path,
                    log_context={"user_id": request.user.pk, "upload_id": upload_id, "asset": "schedule"},
                ),
                "content_type": schedule_meta["content_type"],
                "path": disk_path,
            }
            pending_payload["schedule_path"] = disk_path

        _store_pending_upload(application.pk, upload_id, pending_payload)
        logger.info(
            "Scholar direct upload initialized for user_id=%s upload_id=%s video=%s schedule=%s",
            request.user.pk,
            upload_id,
            bool(video_meta),
            bool(schedule_meta),
        )
        _set_upload_status(
            application.pk,
            upload_id,
            state="ready",
            message="Временная ссылка получена, начинаем прямую загрузку",
            percent=0,
        )
        return JsonResponse({"ok": True, "upload_targets": upload_targets})
    except YandexDiskError as exc:
        logger.exception(
            "Scholar direct upload init failed for user_id=%s upload_id=%s",
            request.user.pk,
            upload_id,
        )
        _set_upload_status(application.pk, upload_id, state="error", message=str(exc))
        return JsonResponse({"ok": False, "error": str(exc)}, status=502)


@login_required
@ensure_registration_gate("protected")
@require_selection_step(UserInfo.SelectionStep.VIDEO)
@require_POST
@transaction.atomic
def my_video_upload_finalize(request):
    if settings.SCHOLAR_VIDEO_WRITES_PAUSED:
        return JsonResponse({"ok": False, "error": VIDEO_WRITES_PAUSED_MESSAGE}, status=503)
    application = request.selection_application
    SelectionApplication.objects.select_for_update().get(pk=application.pk)
    upload_id = (request.POST.get("upload_id", "") or "").strip()[:128]
    if not upload_id:
        return JsonResponse({"ok": False, "error": "upload_id is required"}, status=400)

    pending = _get_pending_upload(application.pk, upload_id)
    if not pending:
        return JsonResponse({"ok": False, "error": "Сессия загрузки не найдена. Начните загрузку заново."}, status=400)

    instance, _ = ScholarVideo.objects.get_for_update_or_create(request.user, application)
    form = ScholarVideoForm(request.POST, instance=instance)
    if not form.is_valid():
        _set_upload_status(
            application.pk,
            upload_id,
            state="error",
            message="Проверьте форму. Видео должно быть MP4/WebM/MOV, а график — PDF/DOC/DOCX.",
        )
        return JsonResponse({"ok": False, "errors": _form_error_payload(form)}, status=400)

    video_path = pending.get("video_path", "")
    schedule_path = pending.get("schedule_path", "")
    uploaded_assets = []
    started_at = time.monotonic()

    try:
        _set_upload_status(
            application.pk,
            upload_id,
            state="verifying",
            message="Проверяем файлы на Яндекс Диске",
            percent=100,
        )

        if video_path and not resource_exists(video_path, log_context={"user_id": request.user.pk, "upload_id": upload_id, "asset": "video"}):
            raise YandexDiskError("Видео не найдено на Яндекс Диске после загрузки.")
        if schedule_path and not resource_exists(schedule_path, log_context={"user_id": request.user.pk, "upload_id": upload_id, "asset": "schedule"}):
            raise YandexDiskError("Файл графика не найден на Яндекс Диске после загрузки.")

        obj = form.save(commit=False)
        obj.user = request.user

        if video_path:
            obj.file = None
            obj.yandex_disk_path = video_path
            obj.yandex_disk_uploaded_at = timezone.now()
            obj.yandex_disk_error = ""
            obj.reset_transcription()
            uploaded_assets.append(
                {
                    "asset": "video",
                    "new_path": video_path,
                }
            )

        if schedule_path:
            obj.schedule_file = None
            obj.schedule_yandex_disk_path = schedule_path
            obj.schedule_yandex_disk_uploaded_at = timezone.now()
            obj.schedule_yandex_disk_error = ""
            uploaded_assets.append(
                {
                    "asset": "schedule",
                    "new_path": schedule_path,
                }
            )

        _set_upload_status(
            application.pk,
            upload_id,
            state="saving",
            message="Сохраняем запись о видеовизитке",
            percent=100,
        )
        with transaction.atomic():
            obj.save()
    except YandexDiskError as exc:
        logger.exception(
            "Scholar direct upload finalize failed for user_id=%s upload_id=%s elapsed=%.2fs",
            request.user.pk,
            upload_id,
            time.monotonic() - started_at,
        )
        if uploaded_assets:
            _rollback_uploaded_assets(
                uploaded_assets, application_id=application.pk, user_id=request.user.pk, upload_id=upload_id,
            )
            _clear_pending_upload(application.pk, upload_id)
        _set_upload_status(
            application.pk,
            upload_id,
            state="error",
            message=str(exc),
        )
        return JsonResponse({"ok": False, "error": str(exc)}, status=502)
    except Exception:
        logger.exception(
            "Scholar direct upload finalize failed for user_id=%s upload_id=%s elapsed=%.2fs",
            request.user.pk,
            upload_id,
            time.monotonic() - started_at,
        )
        if uploaded_assets:
            _rollback_uploaded_assets(
                uploaded_assets, application_id=application.pk, user_id=request.user.pk, upload_id=upload_id,
            )
            _clear_pending_upload(application.pk, upload_id)
        _set_upload_status(
            application.pk,
            upload_id,
            state="error",
            message="Не удалось завершить загрузку. Попробуйте еще раз.",
        )
        return JsonResponse(
            {"ok": False, "error": "Не удалось завершить загрузку. Попробуйте еще раз."},
            status=500,
        )
    else:
        _clear_pending_upload(application.pk, upload_id)
        _set_upload_status(
            application.pk,
            upload_id,
            state="done",
            message="Загрузка завершена",
            percent=100,
        )
        logger.info(
            "Scholar direct upload finalized for user_id=%s upload_id=%s video_path=%s schedule_path=%s elapsed=%.2fs",
            request.user.pk,
            upload_id,
            obj.yandex_disk_path,
            obj.schedule_yandex_disk_path,
            time.monotonic() - started_at,
        )
        return JsonResponse({"ok": True})


@login_required
@ensure_registration_gate("protected")
@require_selection_step(UserInfo.SelectionStep.VIDEO)
@transaction.atomic
def my_video_page(request):
    application = request.selection_application
    if request.method == "POST":
        if settings.SCHOLAR_VIDEO_WRITES_PAUSED:
            return HttpResponse(VIDEO_WRITES_PAUSED_MESSAGE, status=503)
        instance, _ = ScholarVideo.objects.get_for_update_or_create(request.user, application)
    else:
        instance = ScholarVideo.objects.for_application(request.user.pk, application).first()
        if instance is None:
            instance = ScholarVideo(user=request.user, selection_application=application)
    video_instruction = VideoInstruction.get_current()
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    upload_id = (request.POST.get("upload_id", "") or "").strip()[:128]

    if request.method == "POST":
        form = ScholarVideoForm(request.POST, request.FILES, instance=instance)
        if form.is_valid():
            obj = form.save(commit=False)
            obj.user = request.user
            uploaded_video = form.cleaned_data.get("file")
            uploaded_schedule = form.cleaned_data.get("schedule_file")
            previous_video_path = instance.yandex_disk_path
            previous_schedule_path = instance.schedule_yandex_disk_path
            previous_video_uploaded_at = instance.yandex_disk_uploaded_at
            previous_schedule_uploaded_at = instance.schedule_yandex_disk_uploaded_at
            previous_video_error = instance.yandex_disk_error
            previous_schedule_error = instance.schedule_yandex_disk_error
            uploaded_assets = []
            started_at = time.monotonic()

            logger.info(
                "Scholar video upload started for user_id=%s upload_id=%s video=%s schedule=%s",
                request.user.pk,
                upload_id,
                bool(uploaded_video),
                bool(uploaded_schedule),
            )
            _set_upload_status(
                application.pk,
                upload_id,
                state="preparing",
                message="Подготавливаем файлы к отправке",
                percent=0,
            )

            try:
                uploaded_assets = _upload_scholar_video_assets(obj, form, upload_id=upload_id)
                _set_upload_status(
                    application.pk,
                    upload_id,
                    state="saving",
                    message="Сохраняем запись о видеовизитке",
                    percent=100,
                )
                with transaction.atomic():
                    obj.save()
            except YandexDiskError as exc:
                if uploaded_video and not uploaded_schedule:
                    target_field = "file"
                elif uploaded_schedule and not uploaded_video:
                    target_field = "schedule_file"
                else:
                    target_field = None

                form.add_error(target_field, str(exc))
                if obj.pk:
                    update_kwargs = {"yandex_disk_error": "", "schedule_yandex_disk_error": ""}
                    if target_field == "schedule_file":
                        update_kwargs["schedule_yandex_disk_error"] = str(exc)
                    else:
                        update_kwargs["yandex_disk_error"] = str(exc)
                    ScholarVideo.objects.filter(pk=obj.pk).update(**update_kwargs)
                logger.exception(
                    "Scholar video upload to Yandex Disk failed for user_id=%s upload_id=%s video=%s schedule=%s elapsed=%.2fs",
                    request.user.pk,
                    upload_id,
                    bool(uploaded_video),
                    bool(uploaded_schedule),
                    time.monotonic() - started_at,
                )
                _set_upload_status(
                    application.pk,
                    upload_id,
                    state="error",
                    message=str(exc),
                )
                messages.error(request, str(exc))
                if is_ajax:
                    return JsonResponse(
                        {
                            "ok": False,
                            "errors": _form_error_payload(form),
                        },
                        status=502,
                    )
            except Exception:
                if uploaded_assets:
                    _rollback_uploaded_assets(
                        uploaded_assets, application_id=application.pk, user_id=request.user.pk, upload_id=upload_id,
                    )
                    obj.yandex_disk_path = previous_video_path
                    obj.schedule_yandex_disk_path = previous_schedule_path
                    obj.yandex_disk_uploaded_at = previous_video_uploaded_at
                    obj.schedule_yandex_disk_uploaded_at = previous_schedule_uploaded_at
                    obj.yandex_disk_error = previous_video_error
                    obj.schedule_yandex_disk_error = previous_schedule_error
                logger.exception(
                    "Unexpected scholar video upload failure for user_id=%s upload_id=%s video=%s schedule=%s elapsed=%.2fs",
                    request.user.pk,
                    upload_id,
                    bool(uploaded_video),
                    bool(uploaded_schedule),
                    time.monotonic() - started_at,
                )
                _set_upload_status(
                    application.pk,
                    upload_id,
                    state="error",
                    message="Не удалось завершить загрузку. Попробуйте еще раз.",
                )
                form.add_error(None, "Не удалось завершить загрузку. Попробуйте еще раз.")
                messages.error(request, "Не удалось завершить загрузку видеовизитки.")
                if is_ajax:
                    return JsonResponse(
                        {
                            "ok": False,
                            "errors": _form_error_payload(form),
                        },
                        status=500,
                    )
            else:
                logger.info(
                    "Scholar video saved for user_id=%s upload_id=%s video_path=%s schedule_path=%s elapsed=%.2fs",
                    request.user.pk,
                    upload_id,
                    obj.yandex_disk_path,
                    obj.schedule_yandex_disk_path,
                    time.monotonic() - started_at,
                )
                _set_upload_status(
                    application.pk,
                    upload_id,
                    state="done",
                    message="Загрузка завершена",
                    percent=100,
                )
                messages.success(request, "Данные по видеовизитке сохранены.")
                if is_ajax:
                    return JsonResponse({"ok": True})
                return redirect(application_url("my_video_page", application))
        else:
            logger.info(
                "ScholarVideoForm invalid for user_id=%s errors=%s",
                request.user.pk,
                form.errors.as_json(),
            )
            _set_upload_status(
                application.pk,
                upload_id,
                state="error",
                message="Проверьте форму. Видео должно быть MP4/WebM/MOV, а график — PDF/DOC/DOCX.",
            )
            messages.error(request, "Проверь форму. Видео должно быть MP4/WebM/MOV, а график — PDF/DOC/DOCX.")
            if is_ajax:
                return JsonResponse(
                    {
                        "ok": False,
                        "errors": _form_error_payload(form),
                    },
                    status=400,
                )
    else:
        form = ScholarVideoForm(instance=instance)

    return render(
        request,
        "video_task.html",
        {
            "form": form,
            "video": instance,
            "video_instruction": video_instruction,
            "video_writes_paused": settings.SCHOLAR_VIDEO_WRITES_PAUSED,
            "active": "my_video_page",
            "now": timezone.now(),
            **build_video_asset_context(instance),
        },
    )


@login_required
@ensure_registration_gate("protected")
@require_selection_step(UserInfo.SelectionStep.VIDEO)
@require_GET
def my_video_upload_status(request):
    application = request.selection_application
    upload_id = (request.GET.get("upload_id", "") or "").strip()[:128]
    if not upload_id:
        return JsonResponse({"ok": False, "error": "upload_id is required"}, status=400)

    payload = _get_upload_status_payload(application.pk, upload_id)
    if not payload:
        return JsonResponse(
            {
                "ok": True,
                "state": "pending",
                "message": "Ожидаем запуск загрузки",
                "percent": None,
                "asset": "",
            }
        )

    return JsonResponse({"ok": True, **payload})


@login_required
@require_selection_step(UserInfo.SelectionStep.TEST)
@require_test_writes_enabled
def test_assignment_complete(request, pk):
    application = request.selection_application
    assignment = get_object_or_404(
        TestAssignment, pk=pk, user=request.user, selection_application=application,
    )

    if request.method == "POST" and assignment.status != TestAssignment.Status.COMPLETED:
        assignment.mark_completed()
        assignment.result_filled_by = None
        assignment.result_filled_at = None
        assignment.save()
    return redirect(application_url("candidate_testing_list", application))


@login_required
def form_step_entry(request):
    user_obj = request.user
    uinfo, _ = UserInfo.objects.get_or_create(user=user_obj)

    return render(
        request,
        "stage_locked.html",
        {
            "user_obj": user_obj,
            "uinfo": uinfo,
        },
    )
