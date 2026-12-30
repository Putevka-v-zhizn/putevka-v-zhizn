from django.db import migrations
from django.db.models import OuterRef, Subquery


def bind_tests_to_first_selection(apps, schema_editor):
    database = schema_editor.connection.alias
    assignments = apps.get_model("review_by_tutor", "TestAssignment").objects.using(database)
    applications = apps.get_model("scholar_form", "SelectionApplication").objects.using(database)
    first_application = applications.filter(selection_id=1, user_id=OuterRef("user_id"))
    assignments = assignments.annotate(first_application_id=Subquery(first_application.values("pk")))
    missing = assignments.filter(first_application_id__isnull=True)
    if missing.exists():
        raise RuntimeError(f"{missing.count()} test assignments have no application for selection 1.")
    assignments.update(selection_application_id=Subquery(first_application.values("pk")))


class Migration(migrations.Migration):
    dependencies = [("review_by_tutor", "0004_selection_application_stages")]

    # Keep application links on rollback. Reconcile post-release writes before restoring old links.
    operations = [migrations.RunPython(bind_tests_to_first_selection, migrations.RunPython.noop)]
