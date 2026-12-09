from django.db import migrations

LEVELS = [
    ("A1", "Beginner", False, 1),
    ("A2", "Elementary", True, 2),
    ("B1", "Intermediate", False, 3),
]


def create_levels(apps, schema_editor):
    Level = apps.get_model("courses", "Level")
    for code, title, active, order in LEVELS:
        Level.objects.get_or_create(
            code=code, defaults={"title": title, "is_active": active, "order": order}
        )


class Migration(migrations.Migration):
    dependencies = [("courses", "0001_initial")]

    operations = [migrations.RunPython(create_levels, migrations.RunPython.noop)]
