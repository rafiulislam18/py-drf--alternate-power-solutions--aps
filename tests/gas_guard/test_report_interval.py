"""
Offline per site: scales report every 15 minutes to every 2 hours (to save
battery), so each site's usual interval is the median gap of its last 20
readings, and it's offline after 2 × that + 30 minutes without a reading, never
less than GAS_GUARD_OFFLINE_AFTER_HOURS (2 h here). A new site with too few
readings uses the minimum.

Also: use, the level chart and refills work with readings 2 hours apart.

Cylinder maths: tare 15 kg, full 48 kg → pct = (total − 15) / 48.
"""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.gas_guard.users.models import GasGuardUser
from apps.gas_guard.weight_scale.models import ScaleDevice, WeightReading
from apps.gas_guard.weight_scale.services import (
    daily_consumption,
    level_series,
    offline_after,
    recent_readings,
    refill_times,
    report_interval,
    site_payload,
)

from .conftest import auth_client_for

pytestmark = pytest.mark.django_db

MIN = timedelta(minutes=1)
HOUR = timedelta(hours=1)


@pytest.fixture(autouse=True)
def levels(settings):
    settings.GAS_GUARD_LOW_GAS_THRESHOLD_PCT = 30
    settings.GAS_GUARD_CRITICAL_GAS_THRESHOLD_PCT = 10
    settings.GAS_GUARD_OFFLINE_AFTER_HOURS = 2


@pytest.fixture
def owner():
    u = GasGuardUser(email='owner@example.com')
    u.set_password('x')
    u.save()
    return u


def site(owner, key='dev-1'):
    return ScaleDevice.objects.create(device_id=key, name='Kitchen', owner=owner,
                                      tare_kg=Decimal('15.00'), full_gas_kg=Decimal('48.00'))


def reporting(device, every, count, last_ago, total=40.0, now=None):
    """``count`` readings ``every`` apart, the newest ``last_ago`` before now."""
    now = now or timezone.now()
    for i in range(count):
        WeightReading.objects.create(device=device, weight=Decimal(str(total)), unit='kg',
                                     received_at=now - last_ago - i * every)


def status(device):
    return site_payload(device, include_estimate=True)['status']


# ── The interval rule ────────────────────────────────────────────────────────

def test_a_15_minute_site_uses_the_2_hour_minimum(owner):
    kitchen = site(owner)
    reporting(kitchen, 15 * MIN, 21, last_ago=110 * MIN)
    assert report_interval(recent_readings(kitchen)) == 15 * MIN
    assert offline_after(15 * MIN) == 2 * HOUR  # 2 × 15 min + 30 min is under the minimum
    assert status(kitchen) == 'ok'
    late = site(owner, 'dev-2')
    reporting(late, 15 * MIN, 21, last_ago=130 * MIN)
    assert status(late) == 'offline'


def test_a_2_hour_site_is_offline_after_4_and_a_half_hours(owner):
    braai = site(owner)
    reporting(braai, 2 * HOUR, 21, last_ago=3 * HOUR)  # the old fixed 2 h rule said offline
    assert report_interval(recent_readings(braai)) == 2 * HOUR
    assert offline_after(2 * HOUR) == 4 * HOUR + 30 * MIN
    assert status(braai) == 'ok'
    quiet = site(owner, 'dev-2')
    reporting(quiet, 2 * HOUR, 21, last_ago=4 * HOUR + 20 * MIN)
    assert status(quiet) == 'ok'
    gone = site(owner, 'dev-3')
    reporting(gone, 2 * HOUR, 21, last_ago=4 * HOUR + 40 * MIN)
    assert status(gone) == 'offline'


def test_a_new_site_with_few_readings_uses_the_minimum(owner):
    fresh = site(owner)
    reporting(fresh, 2 * HOUR, 5, last_ago=2 * HOUR + 10 * MIN)  # 4 gaps: too few
    assert report_interval(recent_readings(fresh)) is None
    assert status(fresh) == 'offline'
    payload = site_payload(fresh, include_estimate=True)
    assert (payload['reportIntervalHours'], payload['offlineAfterHours']) == (None, 2)


def test_no_readings_at_all_is_offline_with_the_minimum(owner):
    empty = site(owner)
    payload = site_payload(empty, include_estimate=True)
    assert (payload['status'], payload['offlineAfterHours']) == ('offline', 2)


def test_a_late_reading_or_an_outage_does_not_change_the_interval(owner):
    braai = site(owner)
    now = timezone.now()
    times = [now - 20 * MIN - i * 2 * HOUR for i in range(18)]
    times[3] += 50 * MIN  # one reading came 50 min late
    times += [times[-1] - 3 * 24 * HOUR, times[-1] - 3 * 24 * HOUR - 2 * HOUR]  # a 3-day outage before that
    for at in times:
        WeightReading.objects.create(device=braai, weight=Decimal('40'), unit='kg', received_at=at)
    assert report_interval(recent_readings(braai)) == 2 * HOUR


def test_only_the_last_20_gaps_count(owner):
    kitchen = site(owner)
    now = timezone.now()
    for i in range(21):  # the newest 21 readings: every 30 min
        WeightReading.objects.create(device=kitchen, weight=Decimal('40'), unit='kg',
                                     received_at=now - 5 * MIN - i * 30 * MIN)
    for i in range(40):  # long before: every 2 h
        WeightReading.objects.create(device=kitchen, weight=Decimal('40'), unit='kg',
                                     received_at=now - 11 * HOUR - i * 2 * HOUR)
    assert report_interval(recent_readings(kitchen)) == 30 * MIN


def test_the_apis_carry_each_sites_own_values(owner):
    braai = site(owner)
    reporting(braai, 2 * HOUR, 21, last_ago=3 * HOUR)
    client = site_payload(braai, include_estimate=False)
    assert (client['reportIntervalHours'], client['offlineAfterHours'], client['connectivity']['online']) == (
        2, 4.5, True)
    admin = GasGuardUser(email='admin@example.com', is_staff=True)
    admin.set_password('x')
    admin.save()
    data = auth_client_for(admin).get(reverse('admin-site-detail', args=[braai.pk])).data
    assert (data['report_interval_hours'], data['offline_after_hours'], data['status']) == (2, 4.5, 'ok')
    assert data['offline_min_hours'] == 2


# ── Use, the chart and refills with readings 2 hours apart ──────────────────

def at(day, hour, minute=0):
    """A local time on 1–9 Dec 2026."""
    return timezone.make_aware(datetime(2026, 12, day, hour, minute))


def readings(device, rows):
    for when, total in rows:
        WeightReading.objects.create(device=device, weight=Decimal(str(total)), unit='kg', received_at=when)


def test_use_across_midnight_is_split_between_the_days(owner):
    kitchen = site(owner)
    readings(kitchen, [(at(8, 23), 40), (at(9, 1), 39)])  # 1 kg used over 2 h around midnight
    days = {d['date']: d['kg'] for d in daily_consumption(kitchen, days=3, now=at(9, 12))}
    assert (days['2026-12-08'], days['2026-12-09']) == (0.5, 0.5)


def test_use_across_an_outage_is_spread_not_a_spike(owner):
    kitchen = site(owner)
    readings(kitchen, [(at(5, 0), 43), (at(8, 0), 40), (at(8, 2), 40)])  # 3 kg over 3 days offline
    days = {d['date']: d['kg'] for d in daily_consumption(kitchen, days=7, now=at(9, 12))}
    assert [days[f'2026-12-0{d}'] for d in (5, 6, 7, 8)] == [1.0, 1.0, 1.0, 0.0]


def test_the_reading_before_the_window_starts_the_first_drop(owner):
    kitchen = site(owner)
    # The window starts 1 Dec 12:00; 1 kg used between 1 Dec 10:00 and 2 Dec 10:00.
    readings(kitchen, [(at(1, 10), 41), (at(2, 10), 40)])
    days = {d['date']: d['kg'] for d in daily_consumption(kitchen, days=7, now=at(8, 12))}
    assert days['2026-12-02'] == round(10 / 24, 2)  # the share on 2 Dec (it used to be dropped)


def test_chart_breaks_at_an_outage_but_not_between_2_hour_readings(owner):
    braai = site(owner)
    rows = [(at(9, 10) - i * 2 * HOUR, 40) for i in range(10)]  # every 2 h up to 10:00
    rows += [(at(8, 0) - i * 2 * HOUR, 42) for i in range(10)]  # then nothing from 00:00 to 22:00 the day before
    readings(braai, rows)
    series = level_series(braai, at(7, 0), now=at(9, 12))
    breaks = [p for p in series if p[1] is None]
    assert len(breaks) == 1  # the 22-hour gap, never the 2-hour ones
    assert len(series) == 21


def test_no_false_refills_with_2_hour_readings(owner):
    braai = site(owner)
    # 2-hourly readings: steady use with small noise and a short scale error, then one real refill.
    rows = [(at(8, 0) + i * 2 * HOUR, 40 - i * 0.4 + (0.05 if i % 2 else -0.05)) for i in range(10)]
    rows.append((at(8, 20), 5))  # impossible weight (under the tare): skipped
    rows.append((at(8, 22), 63))  # refilled
    readings(braai, rows)
    refills = refill_times(braai, at(7, 0), now=at(9, 0))
    assert refills == [at(8, 22)]
