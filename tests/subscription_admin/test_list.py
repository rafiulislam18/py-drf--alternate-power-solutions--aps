"""
The staff Subscriptions list: one list over both website plans, the worked-out
statuses, the tiles (each count equals its list), search, filters, sorting,
the Active | Archived switch and the permission.
"""

import pytest

from .conftest import LIST, api_as, boss, keys, make_sub, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture
def subs():
    return {
        'paying': make_sub(name='Dylan Pienaar', email='dylan@example.com', paid_days_ago=5, months=8),
        'owed': make_sub(name='M Alexander', email='alex@example.com', paid_days_ago=10, months=14, callouts=2),
        'critical': make_sub(name='Crit Ical', email='crit@example.com', paid_days_ago=1, months=26, callouts=3),
        'overdue': make_sub(name='Walter Scholz', email='walter@example.com', paid_days_ago=40, months=7,
                            callouts=1),
        'cancelled': make_sub(name='Gone Away', email='gone@example.com', active=False, paid_days_ago=60,
                              callouts=2),
        'unfinished': make_sub(name='Never Paid', email='never@example.com', active=False, token='',
                               paid_days_ago=None, months=0),
        'maintenance': make_sub('maintenance', name='Ronald Claase', email='ronald@example.com',
                                address='5 Ravens Manor, Parklands', paid_days_ago=2, inverter_size='8 KW',
                                installed_panels_count='8'),
    }


def key(sub):
    return f'{sub.plan_key}-{sub.pk}'


def test_lists_both_plans_without_unfinished_checkouts(boss, subs):
    res = boss.get(LIST)
    assert res.status_code == 200
    assert set(keys(res)) == {key(s) for name, s in subs.items() if name != 'unfinished'}
    row = next(r for r in res.data['results'] if r['key'] == key(subs['maintenance']))
    assert row['plan_label'] == 'Solar & Inverter Maintenance Plan'
    assert row['sheet_key'] == f'maintenance:{subs["maintenance"].pk}'
    assert row['call_out_balance'] is None and row['has_callouts'] is False
    assert row['inverter_size'] == '8 KW' and row['installed_panels'] == '8'
    assert 'payfast_token' not in row


def test_statuses_are_worked_out(boss, subs):
    res = boss.get(LIST, {'status': 'active,overdue,cancelled,unfinished'})
    status = {r['key']: r['status'] for r in res.data['results']}
    assert status == {
        key(subs['paying']): 'active', key(subs['owed']): 'active', key(subs['critical']): 'active',
        key(subs['overdue']): 'overdue', key(subs['cancelled']): 'cancelled',
        key(subs['unfinished']): 'unfinished', key(subs['maintenance']): 'active',
    }
    assert res.data['counts'] == {'active': 4, 'overdue': 1, 'cancelled': 1, 'unfinished': 1, 'all': 6}


def test_never_paid_but_active_counts_from_its_creation(boss):
    fresh = make_sub(active=True, token='', paid_days_ago=None, created_days_ago=3)
    old = make_sub(email='old@example.com', active=True, token='', paid_days_ago=None, created_days_ago=50)
    res = boss.get(LIST)
    status = {r['key']: r['status'] for r in res.data['results']}
    assert status == {key(fresh): 'active', key(old): 'overdue'}


def test_overdue_starts_at_35_days(boss):
    on_time = make_sub(paid_days_ago=34)
    late = make_sub(email='late@example.com', paid_days_ago=36)
    status = {r['key']: r['status'] for r in boss.get(LIST).data['results']}
    assert status == {key(on_time): 'active', key(late): 'overdue'}


def test_attention_is_active_with_callouts_owed(boss, subs):
    res = boss.get(LIST, {'attention': '1'})
    # 14 months with call-outs owed, critical (3+), and overdue but still active; never the cancelled
    # one (call-outs 2) and never the maintenance plan; months alone don't count.
    assert set(keys(res)) == {key(subs['owed']), key(subs['critical']), key(subs['overdue'])}
    flags = {r['key']: (r['attention'], r['critical']) for r in boss.get(LIST).data['results']}
    assert flags[key(subs['owed'])] == (True, False)
    assert flags[key(subs['critical'])] == (True, True)
    assert flags[key(subs['paying'])] == (False, False)
    assert flags[key(subs['cancelled'])] == (False, False)


def test_tile_counts_match_their_lists(boss, subs):
    summary = boss.get(LIST).data['summary']
    assert summary == {'active': 4, 'attention': 3, 'overdue': 1, 'cancelled': 1}
    for tile, params in (('active', {'status': 'active'}), ('attention', {'attention': '1'}),
                         ('overdue', {'status': 'overdue'}), ('cancelled', {'status': 'cancelled'})):
        assert boss.get(LIST, params).data['count'] == summary[tile], tile


def test_tiles_ignore_the_filters(boss, subs):
    res = boss.get(LIST, {'plan': 'maintenance', 'q': 'Ronald'})
    assert keys(res) == [key(subs['maintenance'])]
    assert res.data['summary'] == {'active': 4, 'attention': 3, 'overdue': 1, 'cancelled': 1}


@pytest.mark.parametrize('q, who', [
    ('walter', 'overdue'), ('alex@example', 'owed'), ('0821234567', None), ('Ravens', 'maintenance'),
])
def test_search(boss, subs, q, who):
    found = set(keys(boss.get(LIST, {'q': q})))
    if who is None:  # everyone has that phone number in the fixture
        assert found == {key(s) for name, s in subs.items() if name != 'unfinished'}
    else:
        assert found == {key(subs[who])}


def test_search_by_comments_and_key(boss, subs):
    sub = subs['paying']
    type(sub).objects.filter(pk=sub.pk).update(staff_comments='Called about the inverter alarm')
    assert keys(boss.get(LIST, {'q': 'inverter alarm'})) == [key(sub)]
    assert key(sub) in keys(boss.get(LIST, {'q': f'monitoring:{sub.pk}'}))
    assert key(sub) in keys(boss.get(LIST, {'q': f'monitoring-{sub.pk}'}))
    assert key(sub) not in keys(boss.get(LIST, {'q': f'maintenance:{sub.pk}'}))


def test_plan_and_status_filters(boss, subs):
    assert keys(boss.get(LIST, {'plan': 'maintenance'})) == [key(subs['maintenance'])]
    assert keys(boss.get(LIST, {'status': 'unfinished'})) == [key(subs['unfinished'])]
    assert set(keys(boss.get(LIST, {'status': 'overdue,cancelled'}))) == {key(subs['overdue']),
                                                                          key(subs['cancelled'])}
    assert boss.get(LIST, {'plan': 'nope', 'status': 'nope'}).data['count'] == 6  # unknown values ignored


def test_orderings(boss, subs):
    def order(o):
        return keys(boss.get(LIST, {'ordering': o}))
    assert order('callouts')[:2] == [key(subs['critical']), key(subs['owed'])]
    assert order('callouts')[-1] == key(subs['maintenance'])  # no call-outs: last
    assert order('months')[0] == key(subs['critical'])
    assert order('payment_age')[0] == key(subs['cancelled'])  # 60 days without a payment
    assert order('last_payment')[0] == key(subs['critical'])  # paid yesterday
    assert order('name')[0] == key(subs['critical'])  # "Crit Ical"
    newest = order('newest')
    assert newest == list(reversed(order('oldest')))


def test_pages_of_25(boss):
    for n in range(27):
        make_sub(email=f'p{n}@example.com')
    first = boss.get(LIST)
    assert first.data['count'] == 27 and first.data['total_pages'] == 2 and len(first.data['results']) == 25
    assert len(boss.get(LIST, {'page': 2}).data['results']) == 2
    assert boss.get(LIST, {'page': 99}).data['page'] == 2


def test_archived_view(boss, subs):
    subs['cancelled'].archive(None)
    res = boss.get(LIST)
    assert key(subs['cancelled']) not in keys(res)
    assert res.data['archived_count'] == 1
    archived = boss.get(LIST, {'archived': '1'})
    assert keys(archived) == [key(subs['cancelled'])]
    assert archived.data['summary'] == {'active': 0, 'attention': 0, 'overdue': 0, 'cancelled': 1}
    assert key(subs['cancelled']) in keys(boss.get(LIST, {'include_archived': '1'}))


def test_needs_subscriptions_view(db, subs):
    assert api_as(staff('reader', perms=['subscriptions.view'])).get(LIST).status_code == 200
    res = api_as(staff('nope', perms=['quotes.view'])).get(LIST)
    assert res.status_code == 403
    assert 'view subscriptions' in res.data['detail']
    client = staff('client-user')
    client.client_profile.role = 'client'
    client.client_profile.save()
    assert api_as(client).get(LIST).status_code == 403
