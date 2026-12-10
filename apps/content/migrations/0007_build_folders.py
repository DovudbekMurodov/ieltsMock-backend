"""File every loose item into a per-skill default folder (see apps/content/folders.py)."""

from django.db import migrations


def forwards(apps, schema_editor):
    from apps.content.folders import build_folders

    build_folders(
        apps.get_model("content", "Pack"),
        apps.get_model("content", "Test"),
        apps.get_model("writing", "WritingTask"),
        apps.get_model("speaking", "SpeakingTopic"),
    )


class Migration(migrations.Migration):
    dependencies = [
        ("content", "0006_pack_visibility"),
        ("writing", "0003_packs"),
        ("speaking", "0003_packs"),
    ]

    # Reversing leaves items in their folders: harmless, and nothing to undo safely.
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
