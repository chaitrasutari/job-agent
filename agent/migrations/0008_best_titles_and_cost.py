import re

from django.db import migrations, models


def move_cost(apps, schema_editor):
    """Older lines about reading titles had their cost in the text."""
    Activity = apps.get_model("agent", "Activity")
    for x in Activity.objects.filter(stage="titles", text__contains=", $").only("text"):
        if m := re.search(r", \$(\d+\.\d{3})", x.text):
            Activity.objects.filter(pk=x.pk).update(cost=m[1], text=x.text[:m.start()] + x.text[m.end():])


class Migration(migrations.Migration):
    dependencies = [("agent", "0007_score_with_sonnet")]
    operations = [
        migrations.AddField("activity", "cost", models.DecimalField(decimal_places=5, max_digits=10, null=True)),
        migrations.AddField("config", "titles_chosen", models.CharField(blank=True, default="", editable=False, max_length=30)),
        migrations.AddField("titlematch", "rank", models.PositiveSmallIntegerField(null=True)),
        migrations.RunPython(move_cost, migrations.RunPython.noop),
    ]
