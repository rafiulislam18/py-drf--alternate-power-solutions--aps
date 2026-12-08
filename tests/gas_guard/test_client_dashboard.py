"""
Tests for the client dashboard refresh: the alert history the hourly check
keeps (low / almost empty / refill, and whether the client was told), refill
detection, gas used this week, a site's level chart and the one-call
dashboard summary.

Free vs paid: a free (unsubscribed) site gets only its current reading. ANY
history (level chart, refills, gas used, sparkline, alert history) is
Monitoring only, and the API leaves it out. Staff see everything.

Cylinder maths: tare 15 kg, full 48 kg → pct = (total − 15) / 48.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.gas_guard.alerts.models import LowGasAlertEvent
from apps.gas_guard.alerts.tasks import check_low_gas
from apps.gas_guard.subscription.models import Subscription
from apps.gas_guard.users.models import GasGuardUser
from apps.gas_guard.weight_scale.models import ScaleDevice, WeightReading
from apps.gas_guard.weight_scale.services import refill_times, week_usage

from .conftest import auth_client_for

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def levels(settings):
    settings.GAS_GUARD_LOW_GAS_THRESHOLD_PCT = 30
    settings.GAS_GUARD_CRITICAL_GAS_THRESHOLD_PCT = 10
    settings.GAS_GUARD_OFFLINE_AFTER_HOURS = 2


def user(email):
    u = GasGuardUser(email=email)
    u.set_password('x')
    u.save()
    return u


@pytest.fixture
def owner():
    return user('owner@example.com')


def site(owner, key='dev-1', name='Kitchen', active=True):
    return ScaleDevice.objects.create(device_id=key, name=name, owner=owner, is_active=active,
                                      tare_kg=Decimal('15.00'), full_gas_kg=Decimal('48.00'))


def read(device, total, ago=timedelta(0)):
    return WeightReading.objects.create(device=device, weight=Decimal(str(total)), unit='kg',
                                        received_at=timezone.now() - ago)


# ── Alert history ────────────────────────────────────────────────────────────

@pytest.fixture
def quiet():
    with patch('apps.gas_guard.alerts.tasks.send_low_gas_email', return_value=True), \
            patch('apps.gas_guard.alerts.tasks.queue_low_gas_push'):
        yield


def check():
    check_low_gas.apply().get()


def test_check_logs_low_critical_and_refill(owner, quiet):
    kitchen = site(owner)
    Subscription.objects.create(user=owner, device=kitchen, is_active=True)
    read(kitchen, 45)
    check()
    assert not LowGasAlertEvent.objects.exists()  # ok: nothing to log
    read(kitchen, 25)
    check()
    read(kitchen, 19)
    check()
    check()  # still almost empty: nothing new
    read(kitchen, 46)
    check()
    events = list(LowGasAlertEvent.objects.order_by('created_at', 'pk').values_list('kind', 'pct', 'owner_notified'))
    assert events == [('low', 21, True), ('critical', 8, True), ('refill', 65, True)]


def test_unmonitored_site_logs_events_the_client_was_not_told(owner, quiet):
    braai = site(owner)
    read(braai, 25)
    check()
    event = LowGasAlertEvent.objects.get()
    assert (event.kind, event.owner_notified) == ('low', False)


def test_offline_site_logs_nothing(owner, quiet):
    kitchen = site(owner)
    read(kitchen, 19, ago=timedelta(hours=5))
    check()
    assert not LowGasAlertEvent.objects.exists()


# ── Refills and this week's use ──────────────────────────────────────────────

def test_refills_are_big_rises_between_good_readings(owner):
    kitchen = site(owner)
    now = timezone.now()
    read(kitchen, 20, timedelta(days=5))
    read(kitchen, 20.5, timedelta(days=4, hours=12))  # 0.5 kg: noise, not a refill
    read(kitchen, 62, timedelta(days=4))  # +41.5 kg: refill
    read(kitchen, 100, timedelta(days=3))  # impossible: ignored
    read(kitchen, 60, timedelta(days=2))
    refills = refill_times(kitchen, now - timedelta(days=7), now)
    assert len(refills) == 1
    assert abs((now - refills[0]) - timedelta(days=4)) < timedelta(minutes=1)


def test_week_usage_counts_since_monday(owner):
    kitchen = site(owner)
    at = lambda day, hour, minute=0: timezone.make_aware(datetime(2026, 12, day, hour, minute))  # noqa: E731
    now = at(9, 12)  # Wednesday; Monday is the 7th
    for when, total in [
        (at(5, 12), 45),  # Saturday
        (at(7, 0), 44),  # 1 kg used before Monday
        (at(9, 11, 30), 42),  # 2 kg this week
        (at(9, 11, 50), 41.5),
    ]:
        WeightReading.objects.create(device=kitchen, weight=Decimal(str(total)), unit='kg', received_at=when)
    assert week_usage(kitchen, now) == pytest.approx(2.5)


# ── A site's level chart ─────────────────────────────────────────────────────

def test_free_site_has_no_level_chart_at_all(owner):
    kitchen = site(owner)
    read(kitchen, 40, timedelta(days=20))
    read(kitchen, 25, timedelta(hours=1))
    client = auth_client_for(owner)
    url = reverse('site-levels', args=[kitchen.pk])
    for rng in ('7d', '30d', None):
        res = client.get(url, {'range': rng} if rng else {})
        assert res.status_code == 403
        assert 'points' not in res.data and 'refills' not in res.data and 'alerts' not in res.data


def test_subscribers_get_7_and_30_days(owner):
    kitchen = site(owner)
    read(kitchen, 40, timedelta(days=20))
    read(kitchen, 25, timedelta(hours=1))
    Subscription.objects.create(user=owner, device=kitchen, is_active=True)
    client = auth_client_for(owner)
    url = reverse('site-levels', args=[kitchen.pk])
    week = client.get(url, {'range': '7d'})
    assert week.status_code == 200
    assert [p[1] for p in week.data['points']] == [21]
    month = client.get(url, {'range': '30d'})
    assert month.status_code == 200
    assert [p[1] for p in month.data['points']] == [52, None, 21]  # the 20-day silence is a break


def test_a_subscription_on_one_site_does_not_unlock_another(owner):
    kitchen = site(owner)
    braai = site(owner, 'dev-2', 'Braai')
    read(braai, 30, timedelta(hours=1))
    Subscription.objects.create(user=owner, device=kitchen, is_active=True)
    client = auth_client_for(owner)
    assert client.get(reverse('site-levels', args=[braai.pk])).status_code == 403
    assert client.get(reverse('site-consumption', args=[braai.pk])).status_code == 403


def test_a_cancelled_subscription_locks_the_history_again(owner):
    kitchen = site(owner)
    read(kitchen, 30, timedelta(hours=1))
    Subscription.objects.create(user=owner, device=kitchen, is_active=False)
    assert auth_client_for(owner).get(reverse('site-levels', args=[kitchen.pk])).status_code == 403


def test_free_site_payload_is_the_current_reading_only(owner):
    kitchen = site(owner)
    read(kitchen, 40, timedelta(days=3))
    read(kitchen, 35, timedelta(hours=1))
    data = auth_client_for(owner).get(reverse('site-detail', args=[kitchen.pk])).data
    assert (data['gasPct'], data['status'], data['estDaysLeft']) == (42, 'ok', None)
    assert data['lastReadingAt'] is not None
    for key in ('spark', 'points', 'refills', 'weekKg', 'lastRefillAt', 'alerts'):
        assert key not in data


def test_staff_see_history_for_every_site(owner):
    kitchen = site(owner)  # nobody pays for it
    read(kitchen, 20, timedelta(days=3))
    read(kitchen, 62, timedelta(days=2))
    LowGasAlertEvent.objects.create(device=kitchen, kind='low', pct=29, owner_notified=False,
                                    created_at=timezone.now() - timedelta(days=4))
    admin = user('admin@example.com')
    admin.is_staff = True
    admin.save()
    client = auth_client_for(admin)
    levels = client.get(reverse('site-levels', args=[kitchen.pk]), {'range': '30d'})
    assert levels.status_code == 200 and len(levels.data['refills']) == 1
    summary = client.get(reverse('sites-summary')).data
    assert str(kitchen.pk) in summary['sites']
    assert [a['kind'] for a in summary['alerts']] == ['low']
    assert client.get(reverse('admin-site-levels', args=[kitchen.pk])).status_code == 200


def test_levels_carry_refills_and_alerts(owner):
    kitchen = site(owner)
    Subscription.objects.create(user=owner, device=kitchen, is_active=True)
    read(kitchen, 20, timedelta(days=3))
    read(kitchen, 62, timedelta(days=2))
    LowGasAlertEvent.objects.create(device=kitchen, kind='low', pct=29, owner_notified=False,
                                    created_at=timezone.now() - timedelta(days=4))
    data = auth_client_for(owner).get(reverse('site-levels', args=[kitchen.pk])).data
    assert len(data['refills']) == 1
    assert [(a['kind'], a['pct'], a['notified']) for a in data['alerts']] == [('low', 29, False)]


def test_someone_elses_site_is_not_found(owner):
    kitchen = site(owner)
    stranger = auth_client_for(user('other@example.com'))
    assert stranger.get(reverse('site-levels', args=[kitchen.pk])).status_code == 404


# ── The dashboard summary ────────────────────────────────────────────────────

def test_summary_covers_my_live_sites_and_recent_alerts(owner):
    kitchen = site(owner)
    off = site(owner, 'dev-2', 'Old', active=False)
    theirs = site(user('other@example.com'), 'dev-3', 'Theirs')
    for d in (kitchen, off, theirs):
        read(d, 40, timedelta(hours=1))
        Subscription.objects.create(user=d.owner, device=d, is_active=True)
    now = timezone.now()
    LowGasAlertEvent.objects.create(device=kitchen, kind='low', pct=30, owner_notified=True,
                                    created_at=now - timedelta(days=2))
    LowGasAlertEvent.objects.create(device=kitchen, kind='critical', pct=9, owner_notified=True,
                                    created_at=now - timedelta(days=1))
    LowGasAlertEvent.objects.create(device=kitchen, kind='low', pct=29, owner_notified=True,
                                    created_at=now - timedelta(days=40))  # too old
    LowGasAlertEvent.objects.create(device=theirs, kind='low', pct=20, owner_notified=True,
                                    created_at=now - timedelta(hours=3))  # not mine
    data = auth_client_for(owner).get(reverse('sites-summary')).data
    assert list(data['sites']) == [str(kitchen.pk)]
    assert data['sites'][str(kitchen.pk)]['spark'][0][1] == 52
    assert [(a['kind'], a['siteName']) for a in data['alerts']] == [('critical', 'Kitchen'), ('low', 'Kitchen')]


def test_summary_leaves_out_free_sites(owner):
    kitchen = site(owner)
    braai = site(owner, 'dev-2', 'Braai')  # free
    Subscription.objects.create(user=owner, device=kitchen, is_active=True)
    for d in (kitchen, braai):
        read(d, 45, timedelta(days=2))
        read(d, 40, timedelta(hours=1))
    now = timezone.now()
    LowGasAlertEvent.objects.create(device=kitchen, kind='low', pct=30, owner_notified=True,
                                    created_at=now - timedelta(days=1))
    LowGasAlertEvent.objects.create(device=braai, kind='low', pct=29, owner_notified=False,
                                    created_at=now - timedelta(hours=5))
    LowGasAlertEvent.objects.create(device=braai, kind='refill', pct=99, owner_notified=False,
                                    created_at=now - timedelta(hours=4))
    data = auth_client_for(owner).get(reverse('sites-summary')).data
    assert list(data['sites']) == [str(kitchen.pk)]  # no spark, week use or refill for the braai
    assert [a['siteName'] for a in data['alerts']] == ['Kitchen']


def test_summary_with_no_subscriptions_is_empty(owner):
    kitchen = site(owner)
    read(kitchen, 40, timedelta(hours=1))
    LowGasAlertEvent.objects.create(device=kitchen, kind='low', pct=30, owner_notified=False,
                                    created_at=timezone.now() - timedelta(days=1))
    assert auth_client_for(owner).get(reverse('sites-summary')).data == {'sites': {}, 'alerts': []}
