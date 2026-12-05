"""
Staff roles: every existing staff account starts as Staff and keeps exactly the
permissions it has. Nobody gets the new ``staff.*`` or ``trash.view_all``
permissions; a superuser chooses the first Admins after deploy.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0007_subscriptions_view_for_existing_staff'),
    ]

    operations = [
        migrations.AddField(
            model_name='staffaccess',
            name='role',
            field=models.CharField(choices=[('staff', 'Staff'), ('admin', 'Admin')], default='staff', max_length=10),
        ),
    ]
