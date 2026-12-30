from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.models import TelegramMessageTask, UserNotification
from scholar_form.models import SelectionStageControl


class Command(BaseCommand):
    help = "Pause or resume selection stage transitions and cancel queued selection notifications."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("pause", "status", "resume"))

    def handle(self, *args, action, **options):
        if action == "status":
            control = SelectionStageControl.objects.get(pk=1)
            active = self.active_telegram_tasks().count()
            self.stdout.write(f"paused={control.paused} telegram_in_flight={active}")
            return

        with transaction.atomic():
            control = SelectionStageControl.lock()
            if action == "resume" and not control.paused:
                raise CommandError("Selection stages are already active.")

            now = timezone.now()
            cancelled = UserNotification.objects.filter(
                notification__selection_application__isnull=False,
                cancelled_at__isnull=True,
            ).filter(Q(tg_sent_at__isnull=True) | Q(email_sent_at__isnull=True)).update(cancelled_at=now)

            status = TelegramMessageTask.Status
            telegram = TelegramMessageTask.objects.filter(selection_notification__isnull=False)
            cancelled_telegram = telegram.filter(
                Q(status__in=(status.PENDING, status.RETRY))
                | Q(status=status.PROCESSING, locked_until__lte=now)
                | Q(status=status.PROCESSING, locked_until__isnull=True)
            ).update(status=status.CANCELLED, locked_by="", locked_until=None, updated_at=now)

            active = self.active_telegram_tasks().count()
            control.paused = action == "pause" or active > 0
            control.save(update_fields=["paused"])

        self.stdout.write(
            f"paused={control.paused} cancelled_notifications={cancelled} "
            f"cancelled_telegram={cancelled_telegram} telegram_in_flight={active}"
        )
        if action == "resume" and active:
            raise CommandError("Telegram deliveries are still in flight. Check status and retry resume.")

    @staticmethod
    def active_telegram_tasks():
        return TelegramMessageTask.objects.filter(
            selection_notification__isnull=False,
            status=TelegramMessageTask.Status.PROCESSING,
            locked_until__gt=timezone.now(),
        )
