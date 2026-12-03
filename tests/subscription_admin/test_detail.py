"""
One subscription in the staff drawer: its details, payments, the client's
dashboard account + tickets, their other subscriptions; editing the comments
and call-out balance; "Use a call-out". Every change lands in the history and
none moves ``updated_at`` (the sheet's "Last Update on Database").
"""

import pytest

from apps.jobs.models import Job, JobCategory
from apps.records.models import AuditLog
from apps.solar_dashboard.models import Site
from apps.subscription.models import Payment

from ..client_portal.conftest import make_client, make_ticket
from ..jobs.conftest import job_categories  # noqa: F401 (autouse fixture)
from .conftest import LIST, api_as, boss, make_sub, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


def url(sub, action=''):
    return f'{LIST}{sub.plan_key}/{sub.pk}/{action + "/" if action else ""}'


def history(sub):
    return list(AuditLog.objects.filter(object_type=sub._meta.label_lower, object_id=str(sub.pk)).order_by('id'))


@pytest.fixture
def sub():
    return make_sub(months=14, callouts=2, payfast_payment_id='pf-1')


# ── details ──────────────────────────────────────────────────────────────────

def test_detail(boss, sub):
    Payment.objects.create(client=sub.client, subscription=sub, amount_gross='99.00', amount_fee='3.45',
                           amount_net='95.55', pf_payment_id='pf-a', payment_status='COMPLETE',
                           item_name='Monthly Subscription', raw_payload={'pf_payment_id': 'pf-a'})
    Payment.objects.create(client=sub.client, subscription=sub, amount_gross='99.00', pf_payment_id='manual-1',
                           payment_status='COMPLETE', raw_payload={'manual_entry': True})
    res = boss.get(url(sub))
    assert res.status_code == 200
    d = res.data
    assert d['key'] == f'monitoring-{sub.pk}' and d['client_name'] == 'Robin Fisher'
    assert d['status'] == 'active' and d['attention'] is True and d['call_out_balance'] == 2
    assert d['has_payfast_token'] is True and d['payfast_payment_id'] == 'pf-1'
    assert 'payfast_token' not in d
    assert [(p['pf_payment_id'], p['source'], p['amount_gross']) for p in d['payments']] == [
        ('manual-1', 'manual', '99.00'), ('pf-a', 'payfast', '99.00')]
    assert d['history_type'] == 'subscription.subscription'
    assert d['account'] is None and d['tickets'] == [] and d['other_subscriptions'] == []


def test_unknown_plan_or_id_is_404(boss, sub):
    assert boss.get(f'{LIST}maintenance/{sub.pk}/').status_code == 404
    assert boss.get(f'{LIST}nope/{sub.pk}/').status_code == 404
    assert boss.get(f'{LIST}monitoring/99999/').status_code == 404


def test_other_subscriptions_with_the_same_email(boss, sub):
    again = make_sub(address='Apt 802, Two Oceans Beach', paid_days_ago=1)  # same client re-signed up
    elsewhere = make_sub('maintenance', email='ROBIN@example.com', active=False, paid_days_ago=90)
    make_sub(email='someone@example.com')
    others = boss.get(url(sub)).data['other_subscriptions']
    assert [(o['key'], o['status']) for o in others] == [
        (f'monitoring-{again.pk}', 'active'), (f'maintenance-{elsewhere.pk}', 'cancelled')]


def test_dashboard_account_needs_a_verified_matching_email(boss, sub):
    make_client('robin-unverified', email='robin@example.com', verified=False)
    assert boss.get(url(sub)).data['account'] is None
    account = make_client('robin', email='Robin@Example.com', company_name='Two Oceans')
    site = Site.objects.create(client=account, name='Flat 802')
    ticket = make_ticket(account, site, title='Inverter alarm')
    d = boss.get(url(sub)).data
    assert d['account'] == {'id': account.pk, 'username': 'robin', 'email': account.email,
                            'name': 'Two Oceans', 'is_active': True}
    assert [(t['id'], t['reference'], t['title']) for t in d['tickets']] == [
        (ticket.pk, ticket.reference, 'Inverter alarm')]


def test_tickets_need_tickets_view(db, sub):
    make_client('robin', email='robin@example.com')
    d = api_as(staff('sales', perms=['subscriptions.view'])).get(url(sub)).data
    assert d['account']['username'] == 'robin' and d['tickets'] is None
    d = api_as(staff('both', perms=['subscriptions.view', 'tickets.view'])).get(url(sub)).data
    assert d['tickets'] == []


# ── editing ──────────────────────────────────────────────────────────────────

def test_edit_comments_and_balance(boss, sub):
    updated_at = sub.updated_at
    res = boss.patch(url(sub), {'staff_comments': '  Offered the 2 call-outs  ', 'call_out_balance': 1},
                     format='json')
    assert res.status_code == 200
    assert res.data['staff_comments'] == 'Offered the 2 call-outs' and res.data['call_out_balance'] == 1
    sub.refresh_from_db()
    assert sub.updated_at == updated_at  # "Last Update on Database" stays PayFast's
    (entry,) = history(sub)
    assert entry.action == 'updated' and entry.section == 'subscriptions' and entry.actor_name == 'boss'
    assert entry.changes == {
        'staff_comments': {'label': 'Comments', 'old': '', 'new': 'Offered the 2 call-outs'},
        'call_out_balance': {'label': 'Call-out balance', 'old': '2', 'new': '1'},
    }


def test_no_change_no_history(boss, sub):
    assert boss.patch(url(sub), {'call_out_balance': 2}, format='json').status_code == 200
    assert history(sub) == []


@pytest.mark.parametrize('body, field', [
    ({'call_out_balance': -1}, 'call_out_balance'),
    ({'call_out_balance': 21}, 'call_out_balance'),
    ({'call_out_balance': True}, 'call_out_balance'),
    ({'call_out_balance': '2'}, 'call_out_balance'),
    ({'staff_comments': 5}, 'staff_comments'),
    ({'staff_comments': 'x' * 5001}, 'staff_comments'),
    ({'payfast_token': 'x'}, 'detail'),
])
def test_edit_validation(boss, sub, body, field):
    res = boss.patch(url(sub), body, format='json')
    assert res.status_code == 400 and field in res.data
    sub.refresh_from_db()
    assert sub.call_out_balance == 2 and sub.payfast_token == 'tok'


def test_maintenance_plan_has_no_callouts(boss):
    sub = make_sub('maintenance')
    res = boss.patch(url(sub), {'call_out_balance': 1}, format='json')
    assert res.status_code == 400 and 'no call-outs' in res.data['detail']
    assert boss.patch(url(sub), {'staff_comments': 'ok'}, format='json').status_code == 200


def test_editing_needs_subscriptions_edit(db, sub):
    reader = api_as(staff('reader', perms=['subscriptions.view']))
    assert reader.get(url(sub)).status_code == 200
    assert reader.patch(url(sub), {'staff_comments': 'x'}, format='json').status_code == 403
    assert reader.post(url(sub, 'use-callout'), {'job': 'APS-001'}, format='json').status_code == 403
    editor = api_as(staff('editor', perms=['subscriptions.view', 'subscriptions.edit']))
    assert editor.patch(url(sub), {'staff_comments': 'x'}, format='json').status_code == 200


# ── use a call-out ───────────────────────────────────────────────────────────

def make_job(number=123, created_by=None):
    return Job.objects.create(number=number, category=JobCategory.objects.first(), client_name='Robin Fisher',
                              created_by=created_by)


def test_use_a_callout_for_a_job(boss, sub):
    make_job()
    res = boss.post(url(sub, 'use-callout'), {'job': 'aps-123', 'note': 'Tripped breaker'}, format='json')
    assert res.status_code == 200 and res.data['call_out_balance'] == 1
    (entry,) = history(sub)
    assert entry.action == 'callout_used' and entry.summary == 'Tripped breaker'
    assert entry.changes == {
        'call_out_balance': {'label': 'Call-out balance', 'old': '2', 'new': '1'},
        'used_for': {'label': 'Used for', 'old': '', 'new': 'APS-123 — Robin Fisher'},
    }


def test_use_a_callout_for_a_ticket(boss, sub):
    account = make_client('robin', email='robin@example.com')
    ticket = make_ticket(account, Site.objects.create(client=account, name='Flat'), title='Alarm')
    res = boss.post(url(sub, 'use-callout'), {'ticket': ticket.reference}, format='json')
    assert res.status_code == 200 and res.data['call_out_balance'] == 1
    (entry,) = history(sub)
    assert entry.changes['used_for']['new'] == f'{ticket.reference} — Alarm' and entry.summary == ''


@pytest.mark.parametrize('body, field', [
    ({}, 'job'),
    ({'job': 'APS-123', 'ticket': 'APS-1001'}, 'job'),
    ({'job': 'APS-999'}, 'job'),
    ({'job': 'hello'}, 'job'),
    ({'ticket': 'APS-1999'}, 'ticket'),
    ({'ticket': 'APS-12'}, 'ticket'),
    ({'job': 'APS-123', 'note': 'x' * 501}, 'note'),
])
def test_use_a_callout_validation(boss, sub, body, field):
    make_job()
    res = boss.post(url(sub, 'use-callout'), body, format='json')
    assert res.status_code == 400 and field in res.data
    sub.refresh_from_db()
    assert sub.call_out_balance == 2 and history(sub) == []


def test_no_callouts_left(boss):
    make_job()
    sub = make_sub(callouts=0)
    res = boss.post(url(sub, 'use-callout'), {'job': 'APS-123'}, format='json')
    assert res.status_code == 400 and 'no free call-outs left' in res.data['detail']
    maintenance = make_sub('maintenance')
    assert boss.post(url(maintenance, 'use-callout'), {'job': 'APS-123'}, format='json').status_code == 400


def test_only_jobs_the_person_can_see(db, sub):
    perms = ['subscriptions.view', 'subscriptions.edit']  # no jobs.view: only their own jobs
    user = staff('tech', perms=perms)
    make_job(123)
    make_job(124, created_by=user)
    api = api_as(user)
    assert api.post(url(sub, 'use-callout'), {'job': 'APS-123'}, format='json').status_code == 400
    assert api.post(url(sub, 'use-callout'), {'job': '124'}, format='json').status_code == 200
