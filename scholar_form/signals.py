import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

import config
from core.ai_tasks import enqueue_scholar_video_transcription
from core.signals import TELEGRAM_CHAT_IDS
from core.telegram_tasks import enqueue_admin_message
from scholar_form.forms import wizard_done
from scholar_form.models import ScholarVideo, ScholarVideoAsset

logger = logging.getLogger(__name__)


@receiver(wizard_done)
def scholar_form_done(sender, instance=None, forms=None, data=None, **kwargs):
    if instance is None:
        return
    username = instance.user
    message_text = (
        f"Анкета успешно заполнена пользователем {username}!\n"
        f"ID анкеты: {instance.pk}"
    )

    for staff_name, chat_id in TELEGRAM_CHAT_IDS.items():
        try:
            enqueue_admin_message(chat_id, message_text)
            logger.info("Scholar form completion notification sent to %s", staff_name)
        except Exception as e:
            logger.error("Failed to send scholar form completion notification to %s: %s", staff_name, e)


@receiver(post_save, sender=ScholarVideo)
def enqueue_scholar_video_ai_task(sender, instance: ScholarVideo, **kwargs):
    try:
        with transaction.atomic():
            enqueue_scholar_video_transcription(instance)
    except Exception as e:
        logger.warning("Failed to enqueue scholar video AI task for %s: %s", instance.pk, e)


@receiver(post_save, sender=ScholarVideo)
def save_scholar_video_asset_paths(sender, instance, raw, using, update_fields, **kwargs):
    if raw:
        return
    for kind, remote_field, local_field in (
        (ScholarVideoAsset.Kind.VIDEO, "yandex_disk_path", "file"),
        (ScholarVideoAsset.Kind.SCHEDULE, "schedule_yandex_disk_path", "schedule_file"),
    ):
        if update_fields is not None and not {remote_field, local_field}.intersection(update_fields):
            continue
        remote_path = getattr(instance, remote_field)
        local_path = getattr(instance, local_field).name or ""
        if remote_path or local_path:
            ScholarVideoAsset.objects.using(using).get_or_create(
                video=instance, kind=kind, remote_path=remote_path, local_path=local_path,
            )
