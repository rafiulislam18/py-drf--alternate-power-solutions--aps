"""
Staff roles (apps.staff.rules): Staff (ticked permissions) or Admin (every
permission, including ones added later). "View staff accounts" / "Manage staff
accounts" replace "superusers only". The escalation rules: only Admins (and
superusers) make Admins or change an Admin's account; other managers can't tick
or untick permissions they don't hold; the last active Admin stays an Admin;
superuser accounts are managed by the developer; nobody becomes a superuser here.
"""

import threading

import pytest
from django.contrib.auth.models import User
from django.db import connection, transaction

from apps.core.models import ClientProfile
from apps.push.models import NotificationPrefs
from apps.records.models import AuditLog
from apps.staff import catalogue, rules
from apps.staff.access import denied_message, permissions_for
from apps.staff.models import StaffAccess

from ..client_portal.conftest import PASSWORD, api_for, login

pytestmark = pytest.mark.django_db
ACCOUNTS = '/staff/accounts/'
NEW = {'name': 'New Person', 'password': 'Strong-Pass-2026', 'confirm_password': 'Strong-Pass-2026'}


def make_staff(username, perms=None, role='staff', active=True, superuser=False):
    user = User.objects.create_user(username, email=f'{username}@aps.example', password=PASSWORD,
                                    first_name=username.capitalize(), is_active=active,
                                    is_superuser=superuser, is_staff=superuser)
    ClientProfile.objects.create(user=user, role='admin', verified_email=user.email)
    if perms is not None or role != 'staff':
        StaffAccess.objects.create(user=user, role=role, permissions=perms or [])
    return user


def make_admin(username, **kw):
    return make_staff(username, role='admin', **kw)


def make_manager(username='manny', extra=()):
    """Manages staff accounts but isn't an Admin."""
    return make_staff(username, perms=['staff.view', 'staff.manage', 'tickets.view', 'tickets.edit', *extra])


def fresh(user):
    return User.objects.get(pk=user.pk)


def account(api, user):
    return api.get(f'{ACCOUNTS}{user.pk}/').data


def patch(api, user, data):
    return api.patch(f'{ACCOUNTS}{user.pk}/', data, format='json')


def create(api, username, **data):
    return api.post(ACCOUNTS, {**NEW, 'username': username, **data}, format='json')


def alerts_on(user):
    return NotificationPrefs.objects.filter(user=user, admin_alerts=True).exists()


@pytest.fixture
def boss(db):
    return make_staff('boss', superuser=True)


# ── the catalogue ────────────────────────────────────────────────────────────

def test_new_permissions_are_not_given_by_default():
    for code in ('staff.view', 'staff.manage', 'trash.view_all'):
        assert code in catalogue.ALL_PERMS
        assert code not in catalogue.DEFAULT_PERMS and code not in catalogue.NO_ROW_PERMS
    assert catalogue.LABELS['trash.view_all'] == 'See & restore everyone’s deletions'


def test_denied_messages_say_ask_an_admin():
    assert denied_message('tickets.edit').endswith('Ask an admin to give it to you.')


# ── roles ────────────────────────────────────────────────────────────────────

def test_existing_accounts_are_staff_with_their_permissions(boss):
    ticked = make_staff('ticked', perms=['jobs.view', 'tickets.edit'])
    no_row = make_staff('norow')
    listed = {a['username']: a for a in api_for(boss).get(ACCOUNTS).data}
    assert listed['ticked']['role'] == 'staff' and listed['ticked']['permissions'] == ['jobs.view', 'tickets.edit']
    assert listed['norow']['role'] == 'staff' and listed['norow']['permissions'] == catalogue.NO_ROW_PERMS
    assert listed['boss']['role'] is None and listed['boss']['is_superuser']


def test_admins_have_every_permission_including_ones_added_later(monkeypatch):
    admin = make_admin('ana')
    staff = make_staff('sam', perms=list(catalogue.ALL_PERMS))
    assert permissions_for(fresh(admin)) == catalogue.ALL_PERMS
    monkeypatch.setattr(catalogue, 'ALL_PERMS', [*catalogue.ALL_PERMS, 'robots.view'])
    monkeypatch.setitem(catalogue.LABELS, 'robots.view', 'View robots')
    assert 'robots.view' in permissions_for(fresh(admin))
    assert 'robots.view' not in permissions_for(fresh(staff))   # Staff: only what's ticked


def test_sign_in_and_me_say_the_role():
    make_admin('ana')
    token = login('ana')
    assert token.data['staff_role'] == 'admin' and token.data['permissions'] == catalogue.ALL_PERMS
    assert token.data['is_superuser'] is False
    make_staff('sam', perms=['jobs.view'])
    assert login('sam').data['staff_role'] == 'staff'
    me = api_for(User.objects.get(username='ana')).get('/accounts/me/')
    assert me.data['staff_role'] == 'admin' and me.data['permissions'] == catalogue.ALL_PERMS


def test_switching_to_admin_and_back_restores_their_ticks(boss):
    api = api_for(boss)
    make_admin('other')   # so Sam isn't the last Admin when switched back
    sam = make_staff('sam', perms=['jobs.view', 'tickets.edit'])
    res = patch(api, sam, {'role': 'admin'})
    assert res.status_code == 200, res.data
    assert res.data['role'] == 'admin' and res.data['permissions'] == catalogue.ALL_PERMS
    assert res.data['staff_permissions'] == ['jobs.view', 'tickets.edit']
    # Permissions are locked while Admin: a change is ignored, the Staff ticks stay.
    res = patch(api, sam, {'permissions': ['reports.view']})
    assert res.status_code == 200 and res.data['staff_permissions'] == ['jobs.view', 'tickets.edit']
    res = patch(api, sam, {'role': 'staff'})
    assert res.status_code == 200
    assert res.data['role'] == 'staff' and res.data['permissions'] == ['jobs.view', 'tickets.edit']
    assert permissions_for(fresh(sam)) == ['jobs.view', 'tickets.edit']


def test_switching_back_can_change_the_ticks_at_the_same_time(boss):
    make_admin('other')
    ana = make_admin('ana', perms=['jobs.view'])
    res = patch(api_for(boss), ana, {'role': 'staff', 'permissions': ['reports.view']})
    assert res.status_code == 200 and res.data['permissions'] == ['reports.view']


def test_created_as_admin_goes_back_to_the_default_read_set(boss):
    api = api_for(boss)
    make_admin('other')
    res = create(api, 'ana', role='admin', permissions=['jobs.delete'])
    assert res.status_code == 201, res.data
    assert res.data['role'] == 'admin' and res.data['permissions'] == catalogue.ALL_PERMS
    ana = User.objects.get(username='ana')
    res = patch(api, ana, {'role': 'staff'})
    assert res.status_code == 200 and res.data['permissions'] == catalogue.DEFAULT_PERMS


def test_an_account_without_a_row_keeps_its_old_read_set(boss):
    make_admin('other')
    old = make_staff('old')
    api = api_for(boss)
    assert patch(api, old, {'role': 'admin'}).status_code == 200
    assert patch(api, old, {'role': 'staff'}).data['permissions'] == catalogue.NO_ROW_PERMS


def test_unknown_role_is_refused(boss):
    sam = make_staff('sam', perms=[])
    assert patch(api_for(boss), sam, {'role': 'owner'}).status_code == 400
    assert create(api_for(boss), 'x1', role='superuser').status_code == 400


# ── admin alerts ─────────────────────────────────────────────────────────────

def test_admin_alerts_turn_on_for_a_new_admin_and_can_be_switched_off(boss):
    api = api_for(boss)
    res = create(api, 'ana', role='admin', admin_alerts=False)
    assert res.status_code == 201 and res.data['admin_alerts'] is True
    sam = make_staff('sam', perms=[])
    assert patch(api, sam, {'role': 'admin', 'admin_alerts': False}).data['admin_alerts'] is True
    assert alerts_on(sam)
    # Afterwards: they switch it off themselves, or any staff manager does.
    ana = User.objects.get(username='ana')
    assert patch(api_for(ana), ana, {'admin_alerts': False}).data['admin_alerts'] is False
    manager = make_manager()
    assert patch(api_for(manager), sam, {'admin_alerts': False}).data['admin_alerts'] is False
    # Staying Admin doesn't turn it back on.
    assert patch(api, sam, {'name': 'Sam S'}).data['admin_alerts'] is False


def test_staff_accounts_keep_alerts_off_unless_asked(boss):
    res = create(api_for(boss), 'sam')
    assert res.data['role'] == 'staff' and res.data['admin_alerts'] is False


# ── who may see and manage staff accounts ────────────────────────────────────

def test_staff_view_and_manage_permissions(boss):
    target = make_staff('target', perms=[])
    nobody = api_for(make_staff('nobody', perms=[c for c in catalogue.ALL_PERMS if not c.startswith('staff.')]))
    viewer = api_for(make_staff('viewer', perms=['staff.view']))
    manage_only = api_for(make_staff('mo', perms=['staff.manage']))

    for url in (ACCOUNTS, f'{ACCOUNTS}{target.pk}/', '/staff/permissions/'):
        assert nobody.get(url).status_code == 403
        assert viewer.get(url).status_code == 200
        assert manage_only.get(url).status_code == 200
    res = nobody.get(ACCOUNTS)
    assert res.data['detail'] == "You don't have permission to view staff accounts. Ask an admin to give it to you."
    assert create(viewer, 'x1').status_code == 403
    assert patch(viewer, target, {'name': 'X'}).status_code == 403
    assert patch(viewer, target, {'admin_alerts': True}).status_code == 403
    assert create(manage_only, 'x2').status_code == 201

    listed = {a['username']: a for a in viewer.get(ACCOUNTS).data}
    assert listed['target']['can_edit'] is False and listed['target']['can_edit_alerts'] is False
    catalogue_for_viewer = viewer.get('/staff/permissions/').data
    assert catalogue_for_viewer['grantable'] == [] and catalogue_for_viewer['can_make_admin'] is False


def test_admins_create_and_edit_other_admins():
    ana = make_admin('ana')
    api = api_for(ana)
    res = create(api, 'ben', role='admin')
    assert res.status_code == 201 and res.data['role'] == 'admin'
    ben = User.objects.get(username='ben')
    res = patch(api, ben, {'name': 'Ben B', 'password': 'Another-Pass-2026', 'confirm_password': 'Another-Pass-2026'})
    assert res.status_code == 200 and res.data['name'] == 'Ben B'
    assert login('ben', 'Another-Pass-2026').status_code == 200
    # Ben (another Admin) can demote Ana: she isn't the last Admin.
    assert patch(api_for(fresh(ben)), ana, {'role': 'staff'}).status_code == 200
    # Admins give any permission.
    res = create(api_for(fresh(ben)), 'cat', permissions=list(catalogue.ALL_PERMS))
    assert res.status_code == 201 and res.data['permissions'] == catalogue.ALL_PERMS
    cat_ = api_for(ben).get('/staff/permissions/').data
    assert cat_['grantable'] == catalogue.ALL_PERMS and cat_['can_make_admin'] is True


def test_managers_who_arent_admins_cant_make_admins():
    manager = make_manager()
    api = api_for(manager)
    assert create(api, 'x1', role='admin').status_code == 403
    assert not User.objects.filter(username='x1').exists()
    sam = make_staff('sam', perms=['tickets.view'])
    res = patch(api, sam, {'role': 'admin'})
    assert res.status_code == 403 and 'Only an Admin' in res.data['detail']
    assert StaffAccess.objects.get(user=sam).role == 'staff'
    # Nor themselves.
    assert patch(api, manager, {'role': 'admin'}).status_code == 403
    data = api.get('/staff/permissions/').data
    assert data['can_make_admin'] is False
    assert data['grantable'] == ['tickets.view', 'tickets.edit', 'staff.view', 'staff.manage']


def test_managers_cant_tick_or_untick_permissions_they_dont_hold():
    manager = make_manager()
    api = api_for(manager)
    sam = make_staff('sam', perms=['reports.view', 'tickets.view'])

    # Ticking one they hold: fine (also staff.manage itself).
    res = patch(api, sam, {'permissions': ['reports.view', 'tickets.view', 'tickets.edit', 'staff.manage']})
    assert res.status_code == 200, res.data
    # Ticking one they don't hold.
    res = patch(api, sam, {'permissions': ['reports.view', 'tickets.view', 'jobs.delete']})
    assert res.status_code == 403 and 'Delete jobs' in res.data['detail']
    # Unticking one they don't hold.
    res = patch(api, sam, {'permissions': ['tickets.view', 'tickets.edit', 'staff.manage']})
    assert res.status_code == 403 and 'View reports' in res.data['detail']
    assert StaffAccess.objects.get(user=sam).permissions == [
        'reports.view', 'tickets.view', 'tickets.edit', 'staff.manage']
    # Nor give themselves more.
    res = patch(api, manager, {'permissions': [*permissions_for(fresh(manager)), 'jobs.delete']})
    assert res.status_code == 403
    # A new account: only what they hold.
    assert create(api, 'x1', permissions=['tickets.view', 'jobs.view']).status_code == 403
    res = create(api, 'x2')   # no list sent: the default read set, cut to what they may give
    assert res.status_code == 201 and res.data['permissions'] == ['tickets.view']


def test_managers_who_arent_admins_cant_change_an_admin_except_alerts():
    make_admin('other')
    ana = make_admin('ana')
    api = api_for(make_manager())
    for data in ({'name': 'Hacked'}, {'email': 'me@evil.example'}, {'is_active': False}, {'role': 'staff'},
                 {'permissions': []},
                 {'password': 'Taken-Over-2026', 'confirm_password': 'Taken-Over-2026'}):
        res = patch(api, ana, data)
        assert res.status_code == 403, data
    assert fresh(ana).check_password(PASSWORD) and fresh(ana).is_active
    assert patch(api, ana, {'admin_alerts': False}).status_code == 200
    listed = account(api, ana)
    assert listed['can_edit'] is False and listed['can_edit_alerts'] is True


# ── the last Admin ───────────────────────────────────────────────────────────

def test_the_last_active_admin_stays_an_admin(boss):
    ana = make_admin('ana')
    make_admin('gone', active=False)   # switched off: doesn't count
    for data in ({'role': 'staff'}, {'is_active': False}):   # the superuser doesn't count either
        res = patch(api_for(boss), ana, data)
        assert res.status_code == 400 and 'last Admin' in res.data['detail'], data
    res = patch(api_for(ana), ana, {'role': 'staff'})   # nor can she step down herself
    assert res.status_code == 400 and 'last Admin' in res.data['detail']
    assert fresh(ana).is_active and StaffAccess.objects.get(user=ana).role == 'admin'
    # Other changes to the last Admin are fine.
    assert patch(api_for(boss), ana, {'name': 'Ana A', 'admin_alerts': False}).status_code == 200
    # With a second active Admin, either can go.
    ben = make_admin('ben')
    assert patch(api_for(ana), ana, {'role': 'staff'}).status_code == 200
    assert patch(api_for(boss), ben, {'is_active': False}).status_code == 400   # Ben is now the last


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('first_change', [{'role': 'staff'}, {'is_active': False}])
def test_two_admins_cant_remove_each_other_at_the_same_time(first_change):
    """Ana's change to Ben is half way (checked, saved, not committed) when Ben's
    change to Ana arrives: Ben's waits for it, then sees he's no longer an Admin.

    Needs PostgreSQL row locks (the test settings use SQLite, which locks whole
    tables): ``pytest tests/staff/test_roles.py -k same_time --ds=config.settings``."""
    if connection.vendor != 'postgresql':
        pytest.skip('needs PostgreSQL row locks')
    ana, ben = make_admin('ana'), make_admin('ben')
    result = {}

    def ben_demotes_ana():
        try:
            result['res'] = patch(api_for(fresh(ben)), ana, {'role': 'staff'})
        finally:
            connection.close()

    with transaction.atomic():
        assert rules.other_active_admin_exists(ben)
        if 'role' in first_change:
            StaffAccess.objects.filter(user=ben).update(role='staff')
        else:
            User.objects.filter(pk=ben.pk).update(is_active=False)
        thread = threading.Thread(target=ben_demotes_ana)
        thread.start()
        thread.join(timeout=3)
        assert thread.is_alive()   # waiting on Ana's change
    thread.join(timeout=15)
    assert result['res'].status_code == 400 and 'last Admin' in result['res'].data['detail']
    assert StaffAccess.objects.get(user=ana).role == 'admin'


def test_admins_can_be_switched_off_when_another_admin_is_left(boss):
    ana, ben = make_admin('ana'), make_admin('ben')
    assert patch(api_for(boss), ana, {'is_active': False}).status_code == 200
    assert not fresh(ana).is_active
    assert patch(api_for(boss), ben, {'role': 'staff'}).status_code == 400


# ── superusers ───────────────────────────────────────────────────────────────

def test_superuser_accounts_are_managed_by_the_developer(boss):
    admin = api_for(make_admin('ana'))
    manager = api_for(make_manager())
    for api in (admin, manager):
        for data in ({'admin_alerts': True}, {'name': 'X'}, {'role': 'admin'}, {'is_active': False},
                     {'password': 'Taken-Over-2026', 'confirm_password': 'Taken-Over-2026'}):
            res = patch(api, boss, data)
            assert res.status_code == 403 and res.data['detail'] == 'Managed by the developer.', data
        listed = account(api, boss)
        assert listed['is_superuser'] and listed['can_edit'] is False and listed['can_edit_alerts'] is False
    assert not alerts_on(boss) and fresh(boss).check_password(PASSWORD)

    # Another superuser: only the alerts switch (the rest is the Django admin).
    dev = api_for(make_staff('dev', superuser=True))
    assert patch(dev, boss, {'admin_alerts': True}).data['admin_alerts'] is True
    assert patch(dev, boss, {'name': 'X'}).status_code == 400
    listed = account(dev, boss)
    assert listed['can_edit'] is False and listed['can_edit_alerts'] is True


def test_nobody_makes_a_superuser_from_the_dashboard(boss):
    sam = make_staff('sam', perms=[])
    for api in (api_for(boss), api_for(make_admin('ana'))):
        for field in ('is_superuser', 'is_staff'):
            assert create(api, f'x-{field}', **{field: True}).status_code == 400
            assert patch(api, sam, {field: True}).status_code == 400
    assert not User.objects.filter(username__startswith='x-').exists()
    assert not fresh(sam).is_superuser and not fresh(sam).is_staff


# ── audit history ────────────────────────────────────────────────────────────

def _changes(user):
    return AuditLog.objects.filter(section='staff', object_id=str(user.pk), action=AuditLog.UPDATED).latest('pk').changes


def test_role_and_permission_changes_are_in_the_audit_history(boss):
    api = api_for(boss)
    make_admin('other')
    sam = make_staff('sam', perms=['jobs.view'])

    patch(api, sam, {'role': 'admin'})
    changes = _changes(sam)
    assert changes['role'] == {'label': 'Role', 'old': 'Staff', 'new': 'Admin'}
    assert changes['permissions'] == {'label': 'Permissions', 'old': 'View jobs — see all jobs',
                                      'new': 'Every permission (Admin)'}
    assert changes['admin_alerts']['new'] == 'Yes'

    patch(api, sam, {'role': 'staff', 'permissions': ['jobs.view', 'reports.view']})
    changes = _changes(sam)
    assert changes['role'] == {'label': 'Role', 'old': 'Admin', 'new': 'Staff'}
    assert changes['permissions']['new'] == 'View jobs — see all jobs; View reports'

    patch(api, sam, {'permissions': ['reports.view']})
    assert _changes(sam)['permissions'] == {'label': 'Permissions', 'old': 'Removed: View jobs — see all jobs',
                                            'new': ''}

    create(api, 'ana', role='admin')
    entry = AuditLog.objects.filter(section='staff', action=AuditLog.CREATED).latest('pk')
    assert entry.summary == 'New Admin account (every permission), receives admin alerts'
