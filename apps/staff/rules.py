"""
Who may change which staff account, and how (the Staff accounts API calls these).

- ``staff.view``: see the list. ``staff.manage``: create and change accounts.
- Superuser accounts: only a superuser changes anything on them, and only
  "Receive admin alerts" here (the rest is the Django admin). Nobody becomes a
  superuser from the dashboard.
- Admin role: only Admins (and superusers) make someone an Admin or change an
  Admin's account. Other managers may only switch an Admin's alerts.
- Permissions: a manager who isn't an Admin can't tick or untick a permission
  they don't hold themselves.
- The last active Admin (superusers don't count) can't stop being an Admin or
  be switched off, so the team can't lock itself out.
"""

from rest_framework.exceptions import PermissionDenied, ValidationError

from . import catalogue
from .access import ADMIN, has_perm, is_admin_role, permissions_for, role_of
from .models import StaffAccess

MANAGED_BY_DEVELOPER = 'Managed by the developer.'
_SUPERUSER_FIELDS = ('is_superuser', 'is_staff')


def can_manage(actor):
    return has_perm(actor, 'staff.manage')


def can_make_admins(actor):
    """Superusers and Admins (who always hold staff.manage)."""
    return bool(actor.is_superuser or is_admin_role(actor))


def grantable(actor):
    """The permission codes ``actor`` may tick or untick on someone else."""
    if not can_manage(actor):
        return []
    return list(catalogue.ALL_PERMS) if can_make_admins(actor) else permissions_for(actor)


def can_edit(actor, target):
    """Details, password, on/off, role and permissions (not the alerts switch)."""
    if target.is_superuser or not can_manage(actor):
        return False
    return role_of(target) != ADMIN or can_make_admins(actor)


def can_edit_alerts(actor, target):
    if target.is_superuser:
        return bool(actor.is_superuser)
    return can_manage(actor)


def stored_permissions(user):
    """The Staff ticks, kept while the account is Admin or switched off."""
    try:
        return catalogue.clean(StaffAccess.objects.get(user=user).permissions)
    except StaffAccess.DoesNotExist:
        return list(catalogue.NO_ROW_PERMS)


def refuse_superuser_fields(data):
    if any(field in data for field in _SUPERUSER_FIELDS):
        raise ValidationError({'detail': 'Superusers can’t be made or changed from the dashboard.'})


def _check_permission_change(actor, before, after):
    allowed = set(grantable(actor))
    outside = [code for code in catalogue.ALL_PERMS if (code in before) != (code in after) and code not in allowed]
    if outside:
        labels = '; '.join(catalogue.LABELS[c] for c in outside)
        raise PermissionDenied(f'You can’t give or take away permissions you don’t have yourself: {labels}.')


def check_create(actor, data):
    """``data``: the validated new account. Fills in the permissions to store."""
    if data['role'] == ADMIN:
        if not can_make_admins(actor):
            raise PermissionDenied('Only an Admin can make someone an Admin.')
        # Stored for a later switch back to Staff; Admins have everything anyway.
        data['permissions'] = list(catalogue.DEFAULT_PERMS)
        data['admin_alerts'] = True
        return
    if data.get('permissions') is None:
        allowed = set(grantable(actor))
        data['permissions'] = [c for c in catalogue.DEFAULT_PERMS if c in allowed]
    _check_permission_change(actor, set(), set(data['permissions']))


def check_update_request(actor, target, data):
    """Before validation: who may touch this account at all."""
    refuse_superuser_fields(data)
    keys = set(data)
    if target.is_superuser:
        if not actor.is_superuser:
            raise PermissionDenied(MANAGED_BY_DEVELOPER)
        if keys - {'admin_alerts'}:
            raise ValidationError({'detail': 'Superusers always have full access — change them in the Django admin. '
                                             'Only “Receive admin alerts” can be changed here.'})
        return
    if keys - {'admin_alerts'} and role_of(target) == ADMIN and not can_make_admins(actor):
        raise PermissionDenied('Only an Admin can change an Admin’s account (you can switch their admin alerts).')


def check_update(actor, target, data):
    """``data``: validated changes to a non-superuser account. Drops permission
    changes for an Admin (they have everything) and turns alerts on for a new Admin."""
    old_role = role_of(target)
    new_role = data.get('role', old_role)
    if new_role == ADMIN and old_role != ADMIN and not can_make_admins(actor):
        raise PermissionDenied('Only an Admin can make someone an Admin.')
    if new_role == ADMIN:
        data.pop('permissions', None)   # locked: the Staff ticks stay as they were
        if old_role != ADMIN:
            data['admin_alerts'] = True
    elif 'permissions' in data:
        _check_permission_change(actor, set(stored_permissions(target)), set(data['permissions']))
    stops_being_admin = old_role == ADMIN and target.is_active and (
        new_role != ADMIN or data.get('is_active') is False)
    if stops_being_admin and not other_active_admin_exists(target):
        raise ValidationError({'detail': f'{target.get_full_name() or target.username} is the last Admin. '
                                         'Make someone else an Admin first.'})


def other_active_admin_exists(target):
    """Is there an active Admin besides ``target``? Superusers don't count. Locks
    every Admin's StaffAccess and User rows (``target``'s too) until the transaction
    ends, so two changes at once (two Admins demoting or switching off each other)
    can't remove the last Admin: the second waits, then sees the first's change."""
    rows = (StaffAccess.objects.select_for_update(of=('self', 'user')).filter(role=ADMIN, user__is_active=True)
            .select_related('user', 'user__client_profile'))
    return any(row.user_id != target.pk and role_of(row.user) == ADMIN for row in rows)
