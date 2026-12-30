from django.core.management.base import BaseCommand
from django.db import transaction

from scholar_form.models import SelectionStageControl


class Command(BaseCommand):
    help = "Pause or resume selection stage transitions and test writes. Existing notifications still deliver."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("pause", "status", "resume"))

    def handle(self, *args, action, **options):
        if action == "status":
            paused = SelectionStageControl.objects.filter(pk=1, paused=True).exists()
        else:
            with transaction.atomic():
                control = SelectionStageControl.lock()
                paused = action == "pause"
                if control.paused != paused:
                    control.paused = paused
                    control.save(update_fields=["paused"])
        self.stdout.write(f"paused={paused}")
