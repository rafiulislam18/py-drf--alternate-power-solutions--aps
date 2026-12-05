"""
Staff accounts API (mounted at ``/staff/``). GET needs ``staff.view`` (or
``staff.manage``); creating and changing need ``staff.manage``. Who may change
what (roles, superusers, the last Admin, permission escalation): ``apps.staff.rules``.

    GET   permissions/        the permission catalogue, by section (+ the default read set, the
                              quick sets, what the signed-in person may give, whether they make Admins)
    GET   accounts/           every staff account (superusers too, read-only)
    POST  accounts/           {username, name, email?, password, confirm_password, role?, permissions?, admin_alerts?}
    GET   accounts/<id>/
    PATCH accounts/<id>/      {name?, email?, is_active?, role?, permissions?, admin_alerts?,
                               password + confirm_password?}

``role``: 'staff' (the ticked permissions) or 'admin' (every permission,
including ones added later). Becoming an Admin turns "Receive admin alerts" on;
it can be switched off afterwards. ``admin_alerts`` = "Receive admin alerts"
(team-wide push alerts, apps.push): a per-account switch, not a permission.
It's the only thing that can be changed on a superuser account here, and only
by a superuser. Nobody can deactivate themselves. Turning an account off ends
its sessions straight away (inactive users fail JWT authentication).
"""

import logging
from functools import partial

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.records import audit
from apps.records.models import AuditLog
from utils.exceptions import custom_exception_handler

from . import catalogue, rules
from .access import ADMIN, has_perm
from .permissions import HasDashboardPerm
from .serializers import (ROLE_LABELS, StaffAccountSerializer, StaffCreateSerializer, StaffUpdateSerializer,
                          set_admin_alerts)

logger = logging.getLogger(__name__)


def staff_users():
    """Staff accounts: role='admin' profiles, plus profile-less Django staff/superusers."""
    return User.objects.filter(
        Q(client_profile__role='admin') | Q(client_profile__isnull=True, is_staff=True)
        | Q(client_profile__isnull=True, is_superuser=True)
    ).select_related('client_profile', 'staff_access', 'notification_prefs').distinct()


def _snapshot(user):
    """What the audit history compares: details, role and the permissions they can use."""
    user = User.objects.get(pk=user.pk)   # fresh: no cached role / permissions
    data = StaffAccountSerializer(user).data
    data['permissions'] = list(catalogue.ALL_PERMS) if data['role'] == ADMIN else data['staff_permissions']
    return data


def _describe_perms(snapshot):
    if snapshot['role'] == ADMIN:
        return 'Every permission (Admin)'
    return '; '.join(catalogue.LABELS.get(c, c) for c in snapshot['permissions']) or 'None'


def _log_staff_change(by, user, before, password_set):
    after = _snapshot(user)
    changes = {}
    for field, label in (('name', 'Name'), ('email', 'Email')):
        if before[field] != after[field]:
            changes[field] = audit.change(label, before[field], after[field])
    for field, label in (('is_active', 'Active'), ('admin_alerts', 'Receive admin alerts')):
        if before[field] != after[field]:
            changes[field] = audit.change(label, 'Yes' if before[field] else 'No', 'Yes' if after[field] else 'No')
    if before['role'] != after['role']:
        changes['role'] = audit.change('Role', ROLE_LABELS.get(before['role'], ''), ROLE_LABELS.get(after['role'], ''))
        changes['permissions'] = audit.change('Permissions', _describe_perms(before), _describe_perms(after))
    else:
        added = [catalogue.LABELS.get(c, c) for c in after['permissions'] if c not in before['permissions']]
        removed = [catalogue.LABELS.get(c, c) for c in before['permissions'] if c not in after['permissions']]
        if added or removed:
            changes['permissions'] = audit.change(
                'Permissions', '; '.join(removed) and f'Removed: {"; ".join(removed)}',
                '; '.join(added) and f'Added: {"; ".join(added)}')
    if changes or password_set:
        by_name = by.get_full_name() or by.username
        audit.log(by, AuditLog.UPDATED, audit.account(user), section='staff', changes=changes,
                  summary=f'Password reset by {by_name}' if password_set else '')


class _StaffAccountsView(APIView):
    permission_classes = [HasDashboardPerm]

    def dashboard_perm(self, request):
        if request.method == 'GET':
            return 'staff.manage' if has_perm(request.user, 'staff.manage') else 'staff.view'
        return 'staff.manage'

    def get_exception_handler(self):
        return partial(custom_exception_handler, keep_fields=True)

    def account(self, user):
        return StaffAccountSerializer(user, context={'actor': self.request.user}).data


class PermissionCatalogueView(_StaffAccountsView):
    def get(self, request):
        return Response({
            'sections': [{'key': s['key'], 'label': s['label'],
                          'perms': [{'code': f"{s['key']}.{a}", 'action': a, 'label': label, 'read': read,
                                     'hint': catalogue.HINTS.get(f"{s['key']}.{a}", '')}
                                    for a, label, read in catalogue.section_perms(s)]}
                         for s in catalogue.SECTIONS],
            'default': catalogue.DEFAULT_PERMS,
            # Quick sets: Read only (every READ permission) / Everything / Nothing.
            'presets': catalogue.PRESETS,
            # What the signed-in person may tick / untick on others, and whether they make Admins.
            'grantable': rules.grantable(request.user),
            'can_make_admin': rules.can_manage(request.user) and rules.can_make_admins(request.user),
        })


class StaffAccountListView(_StaffAccountsView):
    def get(self, request):
        users = staff_users().order_by('-is_superuser', '-is_active', 'first_name', 'username')
        return Response([self.account(u) for u in users])

    def post(self, request):
        rules.refuse_superuser_fields(request.data)
        ser = StaffCreateSerializer(data=request.data, context={'request': request})
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        rules.check_create(request.user, data)
        user = ser.save()
        alerts = ', receives admin alerts' if data.get('admin_alerts') else ''
        if data['role'] == ADMIN:
            summary = f'New Admin account (every permission){alerts}'
        else:
            summary = f'New staff account with {len(data["permissions"])} permission(s){alerts}'
        audit.log(request.user, AuditLog.CREATED, audit.account(user), section='staff', summary=summary)
        logger.info(f'{request.user.username} created {data["role"]} account {user.username} '
                    f'with {len(data["permissions"])} stored permission(s)')
        return Response(self.account(user), status=status.HTTP_201_CREATED)


class StaffAccountDetailView(_StaffAccountsView):
    def get_user(self, pk):
        return get_object_or_404(staff_users(), pk=pk)

    def get(self, request, pk):
        return Response(self.account(self.get_user(pk)))

    def patch(self, request, pk):
        user = self.get_user(pk)
        rules.check_update_request(request.user, user, request.data)
        if user.pk == request.user.pk and request.data.get('is_active') is False:
            return Response({'detail': 'You can’t turn off your own account.'}, status=status.HTTP_400_BAD_REQUEST)
        ser = StaffUpdateSerializer(user, data=request.data, partial=True, context={'request': request})
        ser.is_valid(raise_exception=True)
        with transaction.atomic():
            before = _snapshot(user)
            if user.is_superuser:
                # Only the alerts switch: the account itself (and its profile) stays untouched.
                set_admin_alerts(user, ser.validated_data.get('admin_alerts', before['admin_alerts']))
            else:
                rules.check_update(request.user, user, ser.validated_data)
                ser.save()
            _log_staff_change(request.user, user, before, 'password' in ser.validated_data)
        if user.pk == request.user.pk:   # changed their own role: answer with what they can do now
            request.user.refresh_from_db()
            request.user._dashboard_perms = None
        logger.info(f'{request.user.username} updated staff account {user.username}: {sorted(ser.validated_data)}')
        return Response(self.account(User.objects.get(pk=user.pk)))
