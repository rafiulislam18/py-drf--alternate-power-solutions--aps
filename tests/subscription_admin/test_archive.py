"""
Archiving subscriptions.

Automatically: a subscription that becomes CANCELLED (inactive after being
paid at least once: PayFast's CANCELLED notification, or the customer
cancelling) is archived by the system; a new payment brings an automatically
archived one back. One archived by hand stays archived. Payments and cancels
land in the subscription's history.

By hand: archive / unarchive / bulk (subscriptions.archive), and the one-off
``archive_finished --subscriptions`` for the ones cancelled before.
"""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command

from apps.records.models import AuditLog
from apps.subscription_portal.providers import _make_ref

from ..client_portal.conftest import api_for, make_client
from .conftest import LIST, api_as, boss, make_sub, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db

NOTIFY = {'monitoring': '/subscription/payfast-notify/', 'maintenance': '/request-solar-cleaning/payfast-notify/'}
AMOUNT = {'monitoring': '99.00', 'maintenance': '199.00'}
VIEWS = {'monitoring': 'apps.subscription.views', 'maintenance': 'apps.request_solar_cleaning.views'}


def history(sub):
    return list(AuditLog.objects.filter(object_type=sub._meta.label_lower, object_id=str(sub.pk))
                .order_by('id').values_list('action', 'summary', 'actor_name'))


def itn(client, sub, status='COMPLETE', pf='pf-1'):
    data = {'m_payment_id': str(sub.pk), 'pf_payment_id': pf, 'payment_status': status,
            'item_name': 'Monthly Subscription', 'amount_gross': AMOUNT[sub.plan_key], 'token': 'tok'}
    with patch(f'{VIEWS[sub.plan_key]}.verify_payfast_ip', return_value=True), \
         patch(f'{VIEWS[sub.plan_key]}.EmailMessage'):
        assert client.post(NOTIFY[sub.plan_key], data=data).status_code == 200
    sub.refresh_from_db()


# ── PayFast notifications ────────────────────────────────────────────────────

@pytest.mark.parametrize('plan', ['monitoring', 'maintenance'])
def test_payfast_cancel_archives_and_a_new_payment_unarchives(client, plan):
    sub = make_sub(plan, months=3)
    itn(client, sub, 'CANCELLED')
    assert not sub.is_active and sub.is_archived and sub.archive_reason == 'auto'
    assert sub.archive_note == 'cancelled' and sub.archived_by is None
    itn(client, sub, 'COMPLETE', pf='pf-again')
    assert sub.is_active and not sub.is_archived
    amount = AMOUNT[plan]
    assert history(sub) == [
        ('cancelled', 'Cancelled at PayFast', ''),
        ('archived', 'Archived automatically: cancelled', ''),
        ('payment_received', f'R{amount} · month 4', ''),
        ('unarchived', 'Unarchived automatically: a new payment came in', ''),
    ]


def test_cancelling_an_unpaid_checkout_does_not_archive(client):
    sub = make_sub(active=False, token='', paid_days_ago=None, months=0)
    itn(client, sub, 'CANCELLED')
    assert not sub.is_archived
    assert history(sub) == [('cancelled', 'Cancelled at PayFast', '')]


def test_first_payment_is_in_the_history(client):
    sub = make_sub(active=False, token='', paid_days_ago=None, months=0)
    itn(client, sub)
    assert sub.is_active and not sub.is_archived
    assert history(sub) == [('payment_received', 'R99.00 · month 1', '')]


def test_twelfth_payment_earns_the_callouts(client):
    sub = make_sub(months=11, callouts=0)
    itn(client, sub)
    assert sub.call_out_balance == 2
    entry = AuditLog.objects.get(action='payment_received')
    assert entry.summary == 'R99.00 · month 12 · 2 free call-outs earned'
    assert entry.changes == {'call_out_balance': {'label': 'Call-out balance', 'old': '0', 'new': '2'}}


def test_payfast_retry_adds_nothing(client):
    sub = make_sub(months=3)
    itn(client, sub)
    itn(client, sub)  # the same pf_payment_id again
    assert sub.subscription_length == 4
    assert [a for a, _, _ in history(sub)] == ['payment_received']


def test_archived_by_hand_stays_archived_on_a_payment(client):
    sub = make_sub(months=3)
    sub.archive(None)  # e.g. a test / duplicate row
    itn(client, sub)
    assert sub.is_archived and sub.archive_reason == 'manual'


def test_unarchived_by_hand_while_cancelled_stays_active(client, boss):
    sub = make_sub(months=3)
    itn(client, sub, 'CANCELLED')
    assert boss.post(f'{LIST}monitoring/{sub.pk}/unarchive/').status_code == 200
    itn(client, sub, 'CANCELLED')  # PayFast repeats itself: no new transition
    sub.refresh_from_db()
    assert not sub.is_archived


# ── the customer's own cancel ────────────────────────────────────────────────

@patch('apps.subscription_portal.cancellation.cancel_payfast_subscription', return_value=True)
def test_client_dashboard_cancel_is_in_the_history_in_the_clients_name(_pf):
    sub = make_sub(email='sipho@acme.example')
    account = make_client('sipho', email='sipho@acme.example')
    res = api_for(account).post('/client-portal/subscriptions/cancel/', {'ref': _make_ref('inverter', sub.pk)},
                                format='json')
    assert res.status_code == 200
    sub.refresh_from_db()
    assert not sub.is_active and sub.is_archived and sub.archived_by is None  # archived by the system
    entries = AuditLog.objects.filter(object_type='subscription.subscription', object_id=str(sub.pk)).order_by('id')
    cancel, archived = entries
    assert (cancel.action, cancel.actor_id, cancel.actor_role) == ('cancelled', account.pk, 'client')
    assert cancel.summary == 'Cancelled by the customer (client dashboard)' and cancel.section == 'subscriptions'
    assert (archived.action, archived.actor_id) == ('archived', None)


@patch('apps.subscription_portal.cancellation.cancel_payfast_subscription', return_value=True)
def test_public_portal_cancel_archives_too(_pf):
    from apps.subscription_portal.cancellation import cancel_for_email
    sub = make_sub('maintenance', email='lee@example.com')
    code, _ = cancel_for_email('lee@example.com', _make_ref('solar', sub.pk), source='Manage your subscriptions page')
    assert code == 200
    sub.refresh_from_db()
    assert sub.is_archived
    assert history(sub)[0] == ('cancelled', 'Cancelled by the customer (Manage your subscriptions page)', '')


# ── by hand ──────────────────────────────────────────────────────────────────

def test_archive_and_unarchive_by_hand(boss):
    sub = make_sub('maintenance')
    res = boss.post(f'{LIST}maintenance/{sub.pk}/archive/')
    assert res.status_code == 200
    assert res.data['key'] == f'maintenance-{sub.pk}' and res.data['archive_reason'] == 'manual'
    assert boss.get(f'{LIST}maintenance/{sub.pk}/').data['archived_at']  # still opens
    assert boss.post(f'{LIST}maintenance/{sub.pk}/unarchive/').data['archived_at'] is None
    assert [(a, s) for a, s, _ in history(sub)] == [('archived', 'Archived'), ('unarchived', 'Unarchived')]
    assert set(AuditLog.objects.values_list('section', flat=True)) == {'subscriptions'}


def test_bulk_archive(boss):
    a, b = make_sub(), make_sub('maintenance')
    res = boss.post(f'{LIST}bulk-archive/', {'ids': [f'monitoring-{a.pk}', f'maintenance-{b.pk}',
                                                     'monitoring-99999', 'nope-1', 7], 'archived': True},
                    format='json')
    assert res.status_code == 200
    assert res.data['done'] == [f'monitoring-{a.pk}', f'maintenance-{b.pk}']
    assert res.data['skipped'] == ['monitoring-99999']
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_archived and b.is_archived


def test_archiving_needs_subscriptions_archive(db):
    sub = make_sub()
    editor = api_as(staff('editor', perms=['subscriptions.view', 'subscriptions.edit']))
    assert editor.post(f'{LIST}monitoring/{sub.pk}/archive/').status_code == 403
    assert editor.post(f'{LIST}bulk-archive/', {'ids': [f'monitoring-{sub.pk}'], 'archived': True},
                       format='json').status_code == 403
    archiver = api_as(staff('archiver', perms=['subscriptions.view', 'subscriptions.archive']))
    assert archiver.post(f'{LIST}monitoring/{sub.pk}/archive/').status_code == 200


def test_staff_cannot_cancel(boss):
    """No cancel anywhere in the staff API: only the customer cancels."""
    sub = make_sub()
    assert boss.post(f'{LIST}monitoring/{sub.pk}/cancel/').status_code == 404
    assert boss.patch(f'{LIST}monitoring/{sub.pk}/', {'is_active': False}, format='json').status_code == 400
    sub.refresh_from_db()
    assert sub.is_active


# ── the one-off archive of the ones cancelled before ─────────────────────────

def test_archive_finished_subscriptions():
    cancelled = make_sub(active=False)
    cancelled_maintenance = make_sub('maintenance', active=False)
    unarchived_before = make_sub(email='x@example.com', active=False)
    AuditLog.record(None, 'unarchived', unarchived_before)
    paying = make_sub(email='paying@example.com')
    never_paid = make_sub(email='never@example.com', active=False, token='', paid_days_ago=None)

    out = StringIO()
    call_command('archive_finished', '--subscriptions', '--dry-run', stdout=out)
    assert 'Cancelled monitoring subscriptions: 1 would be archived (1 left alone' in out.getvalue()
    assert 'Cancelled maintenance subscriptions: 1 would be archived.' in out.getvalue()
    assert 'Jobs' not in out.getvalue()

    call_command('archive_finished', '--subscriptions', stdout=StringIO())
    for sub, archived in ((cancelled, True), (cancelled_maintenance, True), (unarchived_before, False),
                          (paying, False), (never_paid, False)):
        sub.refresh_from_db()
        assert sub.is_archived is archived
    assert cancelled.archive_reason == 'auto' and cancelled.archive_note == 'cancelled'
