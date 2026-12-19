from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("nto_travel", "0004_ntoapplicationreview_ntoapplicationread_and_more")]
    operations = [
        migrations.AddField(
            model_name="ntoapplicationprofile",
            name="justification",
            field=models.TextField(blank=True, default=""),
        ),
    ]
