import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def copy_selection_steps(apps, schema_editor):
    database = schema_editor.connection.alias
    application = apps.get_model("scholar_form", "SelectionApplication").objects.using(database)
    profile = apps.get_model("scholar_form", "UserInfo").objects.using(database)
    control = apps.get_model("scholar_form", "SelectionStageControl").objects.using(database)
    control.create(pk=1)

    stages = ("form", "test", "ml", "video", "interview_prep", "after_interview")
    profiles = profile.filter(user_id__isnull=False, selection_step__in=stages)
    legacy = profiles.filter(user_id=OuterRef("user_id"))
    application.filter(selection_id=1, user_id__in=profiles.values("user_id")).update(
        selection_step=Subquery(legacy.values("selection_step")[:1]),
    )
    missing = profiles.exclude(selection_step="form").exclude(
        user_id__in=application.filter(selection_id=1).values("user_id"),
    )
    if missing.exists() and not apps.get_model("scholar_form", "Selection").objects.using(database).filter(pk=1).exists():
        raise RuntimeError("Season 1 is required to preserve open selection stages.")
    for user_id, step in missing.values_list("user_id", "selection_step").iterator():
        application.create(user_id=user_id, selection_id=1, selection_step=step)

    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('scholar_form', '0011_seasonal_questionnaire'),
    ]

    operations = [
        migrations.CreateModel(
            name='SelectionStageControl',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('paused', models.BooleanField(default=False)),
            ],
        ),
        migrations.AddField(
            model_name='selectionapplication',
            name='selection_step',
            field=models.CharField(choices=[('form', 'Анкета'), ('test', 'Тестирование способностей'), ('ml', 'Мотивационное письмо'), ('video', 'Видеовизитка'), ('interview_prep', 'Подготовка к собеседованию'), ('after_interview', 'После собеседования')], db_index=True, default='form', max_length=32),
        ),
        migrations.CreateModel(
            name='SelectionStageEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('previous_step', models.CharField(choices=[('form', 'Анкета'), ('test', 'Тестирование способностей'), ('ml', 'Мотивационное письмо'), ('video', 'Видеовизитка'), ('interview_prep', 'Подготовка к собеседованию'), ('after_interview', 'После собеседования')], max_length=32)),
                ('new_step', models.CharField(choices=[('form', 'Анкета'), ('test', 'Тестирование способностей'), ('ml', 'Мотивационное письмо'), ('video', 'Видеовизитка'), ('interview_prep', 'Подготовка к собеседованию'), ('after_interview', 'После собеседования')], max_length=32)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
                ('application', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='stage_events', to='scholar_form.selectionapplication')),
            ],
        ),
        migrations.RunPython(copy_selection_steps, migrations.RunPython.noop),
    ]
