import django.db.models.deletion
from django.db import migrations, models


def remove_window_constraint(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(
            "ALTER TABLE scholar_form_selection DROP CONSTRAINT selection_published_no_overlap"
        )


def add_window_constraint(schema_editor, column):
    if schema_editor.connection.vendor == "postgresql":
        field = schema_editor.quote_name(column)
        schema_editor.execute(f"""
            ALTER TABLE scholar_form_selection
            ADD CONSTRAINT selection_published_no_overlap
            EXCLUDE USING gist ({field} WITH =, tstzrange(opens_at, closes_at, '[)') WITH &&)
            WHERE (state = 'published')
        """)


def add_code_constraint(apps, schema_editor):
    add_window_constraint(schema_editor, "direction")


def add_direction_constraint(apps, schema_editor):
    add_window_constraint(schema_editor, "direction_id")


def link_directions(apps, schema_editor):
    selection = apps.get_model("scholar_form", "Selection").objects.using(schema_editor.connection.alias)
    directions = apps.get_model("scholar_form", "SelectionDirection").objects.using(schema_editor.connection.alias)
    names = {"talents": "Поддержи таланты", "main": "Поддержи таланты", "nto": "НТО"}
    for code in list(selection.order_by().values_list("direction_code", flat=True).distinct()):
        direction = directions.create(code=code, name=names.get(code, code))
        selection.filter(direction_code=code).update(direction_id=direction.pk)
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def restore_codes(apps, schema_editor):
    selection = apps.get_model("scholar_form", "Selection").objects.using(schema_editor.connection.alias)
    directions = apps.get_model("scholar_form", "SelectionDirection").objects.using(schema_editor.connection.alias)
    for direction in directions.iterator():
        selection.filter(direction_id=direction.pk).update(direction_code=direction.code)


class Migration(migrations.Migration):
    dependencies = [("scholar_form", "0008_selection")]

    operations = [
        migrations.RunPython(remove_window_constraint, add_code_constraint),
        migrations.RenameField(model_name="selection", old_name="direction", new_name="direction_code"),
        migrations.AlterField(
            model_name="selection",
            name="direction_code",
            field=models.SlugField(null=True),
        ),
        migrations.CreateModel(
            name="SelectionDirection",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.SlugField("Код", unique=True)),
                ("name", models.CharField("Название", max_length=200)),
            ],
            options={
                "verbose_name": "Направление отбора",
                "verbose_name_plural": "Направления отбора",
                "ordering": ["name", "code"],
            },
        ),
        migrations.AddField(
            model_name="selection",
            name="direction",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                to="scholar_form.selectiondirection",
                verbose_name="Направление",
            ),
        ),
        migrations.RunPython(link_directions, restore_codes),
        migrations.RemoveField(model_name="selection", name="direction_code"),
        migrations.AlterField(
            model_name="selection",
            name="direction",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                to="scholar_form.selectiondirection",
                verbose_name="Направление",
            ),
        ),
        migrations.RunPython(add_direction_constraint, remove_window_constraint),
    ]
