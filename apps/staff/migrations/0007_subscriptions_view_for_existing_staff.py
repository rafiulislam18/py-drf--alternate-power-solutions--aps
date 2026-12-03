"""
New section ``subscriptions`` (Sales → Subscriptions). ``subscriptions.view``
is a read permission, so new staff accounts get it by default; of the staff
accounts that already exist, those who can view quote requests (the rest of
Sales) get it too. Editing and archiving stay off until a superuser ticks them.
"""

from django.db import migrations

CODE = 'subscriptions.view'
NEEDS = 'quotes.view'


def grant(apps, schema_editor):
    StaffAccess = apps.get_model('staff', 'StaffAccess')
    for access in StaffAccess.objects.all():
        have = list(access.permissions or [])
        if NEEDS in have and CODE not in have:
            access.permissions = [*have, CODE]
            access.save(update_fields=['permissions'])


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0006_tools_view_for_existing_staff'),
    ]

    operations = [
        migrations.RunPython(grant, migrations.RunPython.noop),
    ]
