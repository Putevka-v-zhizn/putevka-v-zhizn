import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef

from core.models import MotivationLetter, RegistrationPersonalData
from review_by_tutor.models import Interview, TestAssignment
from scholar_form.models import ScholarVideo, Selection, SelectionApplication, UserInfo, UserPersonalData


CONFIRMED = "confirmed"
ARCHIVE = "archive"
DISPUTED = "disputed"
SKIPPED = "skipped"
MATERIALS = {
    "motivation_letter": MotivationLetter,
    "video": ScholarVideo,
    "test": TestAssignment,
    "interview": Interview,
}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def read_mapping(path, selection_id):
    if path is None:
        return {}
    try:
        mapping = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    except (OSError, ValueError) as exc:
        raise CommandError("Cannot read the approval map as JSON with unique keys.") from exc
    if (
        not isinstance(mapping, dict)
        or mapping.keys() != {"selection_id", "decisions"}
        or type(mapping["selection_id"]) is not int
        or mapping["selection_id"] != selection_id
        or not isinstance(mapping["decisions"], dict)
    ):
        raise CommandError("The approval map must contain the selected selection_id and a decisions object.")
    decisions = {}
    for key, decision in mapping["decisions"].items():
        if not (key.isascii() and key.isdecimal() and len(key) <= 19 and key[0] != "0"):
            raise CommandError("Approval map keys must be positive profile IDs.")
        if decision not in (CONFIRMED, ARCHIVE):
            raise CommandError("Approval map decisions must be confirmed or archive.")
        decisions[int(key)] = decision
    return decisions


def profiles_with_evidence(database):
    annotations = {
        f"has_{name}": Exists(model.objects.using(database).filter(user_id=OuterRef("user_id")))
        for name, model in MATERIALS.items()
    }
    return UserInfo.objects.using(database).annotate(
        **annotations,
        has_planned_exams=Exists(
            UserInfo.planned_exams.through.objects.using(database).filter(userinfo_id=OuterRef("pk")),
        ),
        has_personal_submission=Exists(
            UserPersonalData.objects.using(database).filter(
                user_id=OuterRef("user_id"), submitted_by_user_at__isnull=False,
            ),
        ),
        has_registration_phone=Exists(
            RegistrationPersonalData.objects.using(database).filter(
                user_id=OuterRef("user_id"), phone=OuterRef("phone"),
            ),
        ),
        has_submitted_letter=Exists(
            MotivationLetter.objects.using(database).filter(
                user_id=OuterRef("user_id"), status=MotivationLetter.Status.SUBMITTED,
            ),
        ),
        has_completed_test=Exists(
            TestAssignment.objects.using(database).filter(
                user_id=OuterRef("user_id"), status=TestAssignment.Status.COMPLETED,
            ),
        ),
    ).order_by("pk")


def profile_evidence(profile, defaults):
    evidence = []
    if profile.form_status in (UserInfo.FormStatus.SUBMITTED, UserInfo.FormStatus.APPROVED):
        evidence.append("questionnaire_submitted")
    if profile.selection_step in UserInfo.SelectionStep.values and profile.selection_step != UserInfo.SelectionStep.FORM:
        evidence.append("later_selection_stage")
    if profile.has_submitted_letter:
        evidence.append("motivation_letter_submitted")
    if profile.has_completed_test:
        evidence.append("test_completed")
    participation = bool(evidence)
    if profile.has_personal_submission:
        evidence.append("personal_data_submitted")
    if profile.has_planned_exams or any(
        getattr(profile, name) not in (default, None, "")
        for name, default in defaults.items()
        if name != "phone" or not profile.has_registration_phone
    ):
        evidence.append("profile_has_data_or_activity")
    materials = [name for name in MATERIALS if getattr(profile, f"has_{name}")]
    if profile.history_archived:
        outcome = ARCHIVE
    elif not profile.user_id:
        outcome = DISPUTED
        evidence.append("missing_user")
    elif participation:
        outcome = CONFIRMED
    elif evidence or materials:
        outcome = DISPUTED
    else:
        outcome = SKIPPED
    return outcome, evidence, materials


def transfer_approved_profile(profile, decision, selection, apply, database):
    applications = SelectionApplication.objects.using(database)
    if apply:
        applications = applications.select_for_update()
    application = applications.filter(legacy_profile=profile).first()
    if application is not None and (
        application.user_id != profile.user_id or application.selection_id not in (None, selection.pk)
    ):
        raise CommandError(f"Profile {profile.pk} is linked to a different user or selection.")
    if decision == ARCHIVE:
        if not apply:
            return False
        if application is not None and application.selection_id is not None:
            application.selection = None
            application.save(update_fields=["selection"], using=database)
        if not profile.history_archived:
            profile.history_archived = True
            profile.save(update_fields=["history_archived"], using=database)
        return False

    existing = applications.filter(user_id=profile.user_id, selection=selection).first()
    if existing is not None and existing.legacy_profile_id not in (None, profile.pk):
        raise CommandError(f"Profile {profile.pk} conflicts with an existing application source.")
    if application is not None and existing is not None and existing.pk != application.pk:
        raise CommandError(f"Profile {profile.pk} has two applications that cannot be merged automatically.")
    if not apply:
        return False
    application = application or existing
    if profile.history_archived:
        profile.history_archived = False
        profile.save(update_fields=["history_archived"], using=database)
    if application is None:
        applications.create(user_id=profile.user_id, selection=selection, legacy_profile=profile)
        return True
    if application.selection_id != selection.pk or application.legacy_profile_id != profile.pk:
        application.selection = selection
        application.legacy_profile = profile
        application.save(update_fields=["selection", "legacy_profile"], using=database)
    return False


class Command(BaseCommand):
    help = "Report legacy selection history or apply an approved map. The default is read-only."

    def add_arguments(self, parser):
        parser.add_argument("--selection-id", type=int, required=True, help="Primary key of the target Selection.")
        parser.add_argument(
            "--mapping", type=Path,
            help='Approved JSON map, e.g. {"selection_id": 1, "decisions": {"42": "confirmed", "43": "archive"}}.',
        )
        parser.add_argument("--apply", action="store_true", help="Write only entries listed in --mapping.")
        parser.add_argument("--database", default="default")

    def handle(self, *args, **options):
        selection_id = options["selection_id"]
        database = options["database"]
        apply = options["apply"]
        decisions = read_mapping(options["mapping"], selection_id)
        if apply and not decisions:
            raise CommandError("--apply requires a nonempty approval map.")

        try:
            with transaction.atomic(using=database):
                report = self.transfer(selection_id, decisions, apply, database)
        except IntegrityError:
            raise CommandError("Application constraints conflict with this map. The batch was rolled back.") from None
        self.stdout.write(json.dumps(report, ensure_ascii=True))

    def transfer(self, selection_id, decisions, apply, database):
        selections = Selection.objects.using(database)
        try:
            selection = selections.get(pk=selection_id)
        except Selection.DoesNotExist:
            raise CommandError(f"Selection {selection_id} does not exist.") from None

        selected = UserInfo.objects.using(database).filter(pk__in=decisions).order_by("pk")
        if apply:
            selected = selected.select_for_update()
        unknown = set(decisions) - set(selected.values_list("pk", flat=True))
        if unknown:
            raise CommandError(f"Unknown profile IDs in approval map: {', '.join(map(str, sorted(unknown)))}.")

        defaults = {
            field.attname: field.get_default()
            for field in UserInfo._meta.concrete_fields
            if field.editable and not field.primary_key and not field.is_relation
        }
        counts = dict.fromkeys((CONFIRMED, ARCHIVE, DISPUTED, SKIPPED), 0)
        rows = []
        created = 0
        for profile in profiles_with_evidence(database).iterator():
            outcome, evidence, materials = profile_evidence(profile, defaults)
            decision = decisions.get(profile.pk)
            if decision:
                if outcome == SKIPPED or (decision == CONFIRMED and not profile.user_id):
                    raise CommandError(f"Approval map cannot apply {decision} to profile {profile.pk}.")
                outcome = decision
                created += transfer_approved_profile(profile, decision, selection, apply, database)
            counts[outcome] += 1
            rows.append({
                "profile_id": profile.pk,
                "outcome": outcome,
                "in_approval_map": decision is not None,
                "evidence": evidence,
                "materials": materials,
            })
        return {
            "mode": "apply" if apply else "dry_run",
            "selection_id": selection.pk,
            "direction": selection.direction.code,
            "academic_year": selection.academic_year,
            "counts": counts,
            "applications_linked": SelectionApplication.objects.using(database).filter(selection=selection).count(),
            "applications_created": created,
            "profiles": rows,
        }
