"""Existing staff keep full access.

Superusers are already super admins and need nothing. Every other staff
account becomes an admin with every section, so nobody loses a page they
could open before; a super admin can narrow it afterwards. Nobody is promoted
to super admin here: that is a deliberate step (make_super_admin).
"""

from django.db import migrations

ALL_SECTIONS = ["content", "grading", "students", "course", "analytics", "staff", "settings"]


def forwards(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    StaffAccess = apps.get_model("accounts", "StaffAccess")
    for user in User.objects.filter(is_staff=True, is_superuser=False):
        StaffAccess.objects.get_or_create(user=user, defaults={"sections": ALL_SECTIONS})


class Migration(migrations.Migration):
    dependencies = [("accounts", "0004_staff_access")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
