from django.db import migrations, models


def switch(apps, schema_editor):
    # Only a setting still at the old default changes; resume and letter writing keep theirs.
    apps.get_model("agent", "Config").objects.filter(model_score="claude-opus-5-6").update(model_score="claude-sonnet-5-6")


class Migration(migrations.Migration):
    dependencies = [("agent", "0006_related_titles_and_new_companies")]
    operations = [
        migrations.AlterField("config", "model_score", models.CharField(default="claude-sonnet-5-6", max_length=60)),
        migrations.RunPython(switch, migrations.RunPython.noop),
    ]
