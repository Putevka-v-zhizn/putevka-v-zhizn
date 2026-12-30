import logging

from django.core.mail import EmailMultiAlternatives
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.urls import reverse

import config
from Putevka import settings
from core.bot import send_tg_notification_to_user
from core.models import MotivationLetter
from core.ai_tasks import enqueue_motivation_letter_review
from core.services.email_service import send_email_to_user
from core.telegram_tasks import enqueue_admin_message
from scholar_form.models import UserInfo, UserPersonalData

TELEGRAM_STAFF_CHAT_IDS = config.TELEGRAM_STAFF_CHAT_IDS

import config as app_config

TELEGRAM_CHAT_IDS = app_config.TELEGRAM_STAFF_CHAT_IDS

BASE_URL = config.BASE_URL

logger = logging.getLogger(__name__)





@receiver(post_save, sender=MotivationLetter)
def notify_telegram_on_motivation_letter_save(sender, instance, created, **kwargs):
    if getattr(instance, "_skip_tg_notify", False):
        return

    if not created and instance.status == 'submitted':
        admin_url = f"{BASE_URL}/admin/core/motivationletter/{instance.pk}/change/"

        message_text = (
            f"Новое мотивационное письмо сохранено:\n"
            f"Пользователь: {instance.user.username}\n"
            f"Дата создания: {instance.created_at.strftime('%Y-%m-%d %H:%M')}\n"
            f"Статус: {instance.get_status_display()}\n"
            f"ID письма: {instance.pk}"
            f"\nПросмотреть: {admin_url}"
        )

        for username, chat_id in TELEGRAM_CHAT_IDS.items():
            try:
                enqueue_admin_message(chat_id, message_text)
                logger.info(f"Telegram уведомление о MotivationLetter отправлено {username} ({chat_id})")
            except Exception as e:
                logger.warning(f"Ошибка при отправке Telegram уведомления о MotivationLetter {username}: {e}")


@receiver(pre_save, sender=MotivationLetter)
def remember_old_rating(sender, instance, **kwargs):
    if instance.pk:
        instance._old_rating = type(instance).objects.filter(pk=instance.pk)\
                              .values_list('admin_rating', flat=True).first()

# @receiver(post_save, sender=MotivationLetter)
# def notify_on_rating_change(sender, instance, created, **kwargs):
#     old_rating = getattr(instance, "_old_rating", None)
#     new_rating = getattr(instance, "admin_rating", None)
#     rating_changed = (old_rating is None and new_rating is not None) or (old_rating != new_rating)
#
#     if created or not rating_changed:
#         return
#
#     user_url = f"{BASE_URL}/motivation/"
#
#     message = build_motivation_rating_message(instance, user_url)
#
#     try:
#         send_tg_notification_to_user(
#             instance.user,
#             message,
#             user_url,
#             button_text="📄 Посмотреть письмо"
#         )
#
#         send_email_to_user(
#             subject="Твоё мотивационное письмо оценено",
#             user=instance.user,
#             text=(
#                 "Твоё мотивационное письмо оценено.\n"
#                 f"Открыть письмо: {user_url}\n"
#             ),
#             html=(
#                 "✅ <b>Твоё мотивационное письмо оценено!</b><br>"
#                 f"Открыть письмо: <a href='{user_url}'>перейти к письму</a>"
#             )
#         )
#
#         logger.info(f"TG: уведомление об оценке письма {instance.pk} отправлено пользователю {instance.user}")
#     except Exception as e:
#         logger.warning(e)


@receiver(post_save, sender=UserInfo)
def sync_userinfo_to_personal_data(sender, instance: UserInfo, **kwargs):
    if instance.user is None:
        return

    personal_data, _ = UserPersonalData.objects.get_or_create(user=instance.user)

    fields_map = {
        "last_name": instance.last_name,
        "first_name": instance.first_name,
        "middle_name": instance.middle_name,
        "phone": instance.phone,
        "email": instance.email or instance.user.email,
    }

    changed = False
    for field, value in fields_map.items():
        if getattr(personal_data, field) != value:
            setattr(personal_data, field, value)
            changed = True

    if changed:
        personal_data.save(update_fields=list(fields_map.keys()) + ["updated_at"])

def build_motivation_rating_message(letter, user_url: str) -> str:
    return (
        "✅ <b>Твоё мотивационное письмо оценено!</b>\n"
        "👇 Откройте письмо по ссылке ниже\n"
        f"{user_url}"
    )


@receiver(post_save, sender=MotivationLetter)
def enqueue_motivation_letter_ai_task(sender, instance, **kwargs):
    if getattr(instance, "_recording_submission", False):
        return
    try:
        enqueue_motivation_letter_review(instance)
    except Exception as e:
        logger.warning("Failed to enqueue motivation letter AI review for %s: %s", instance.pk, e)
