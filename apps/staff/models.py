from django.conf import settings
from django.db import models


class StaffAccess(models.Model):
    """The dashboard role and permissions of one staff (non-superuser) account.

    ``role``: Staff (the ticked ``permissions``) or Admin (every permission in
    the catalogue, including ones added later — the role is checked, not a list).
    ``permissions`` is a list of codes from ``apps.staff.catalogue``: the Staff
    ticks. It's left alone while the account is Admin, so switching back to Staff
    restores them. A staff account without a row is Staff with the old read set
    (``catalogue.NO_ROW_PERMS``); superusers never need one (they have everything).
    """

    class Role(models.TextChoices):
        STAFF = 'staff', 'Staff'
        ADMIN = 'admin', 'Admin'

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='staff_access')
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STAFF)
    permissions = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'staff access'
        verbose_name_plural = 'staff access'

    def __str__(self):
        if self.role == self.Role.ADMIN:
            return f'{self.user.username}: Admin'
        return f'{self.user.username}: {len(self.permissions)} permission(s)'
