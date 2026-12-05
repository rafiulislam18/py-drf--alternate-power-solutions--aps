"""Who may do what on the dashboard (staff side)."""

from apps.core.roles import is_dashboard_admin

from . import catalogue

STAFF, ADMIN = 'staff', 'admin'


def _access(user):
    """The StaffAccess row, or None (Django caches the lookup on the user, misses too)."""
    from .models import StaffAccess
    try:
        return user.staff_access
    except StaffAccess.DoesNotExist:
        return None


def role_of(user):
    """'admin' or 'staff' for a staff account (superusers: None — they're neither);
    None for clients / anonymous."""
    if not is_dashboard_admin(user) or user.is_superuser:
        return None
    access = _access(user)
    return access.role if access is not None else STAFF


def is_admin_role(user):
    return role_of(user) == ADMIN


def permissions_for(user):
    """The permission codes ``user`` holds (a list; empty for clients / anonymous).

    Superusers and Admins: the whole catalogue as it is now, so a permission
    added later reaches them without anyone ticking it.
    """
    if not is_dashboard_admin(user):
        return []
    if user.is_superuser or is_admin_role(user):
        return list(catalogue.ALL_PERMS)
    cached = getattr(user, '_dashboard_perms', None)
    if cached is None:
        access = _access(user)
        cached = catalogue.clean(access.permissions) if access is not None else list(catalogue.NO_ROW_PERMS)
        user._dashboard_perms = cached  # once per request (the user object lives one request)
    return cached


def has_perm(user, code):
    return code in permissions_for(user)


def denied_message(code):
    label = catalogue.LABELS.get(code, code)
    return f"You don't have permission to {label[0].lower()}{label[1:]}. Ask an admin to give it to you."
