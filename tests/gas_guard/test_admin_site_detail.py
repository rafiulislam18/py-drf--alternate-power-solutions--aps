"""
Tests for the admin site page's data: paginated readings in a date range, the
CSV export, the gas level chart, usage / days left / today's signal on the
site, and creating a site for a client. Impossible weights (scale errors) never
count as gas used and show as gaps, not levels.

Cylinder maths: tare 15 kg, full 48 kg → pct = (total − 15) / 48.
"""

import csv
import io
from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.gas_guard.subscription.models import Subscription
from apps.gas_guard.users.models import GasGuardUser
from apps.gas_guard.weight_scale.models import ScaleDevice, WeightReading
from apps.gas_guard.weight_scale.services import daily_consumption, level_series

from .conftest import auth_client_for

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner():
    u = GasGuardUser(email='owner@example.com')
    u.set_password('x')
    u.save()
    return u


@pytest.fixture
def staff():
    u = GasGuardUser(email='staff@example.com', is_staff=True)
    u.set_password('x')
    u.save()
    return auth_client_for(u)


@pytest.fixture
def site(owner):
    return ScaleDevice.objects.create(device_id='dev-1', name='Café – Kitchen', owner=owner,
                                      tare_kg=Decimal('15.00'), full_gas_kg=Decimal('48.00'))


def read(device, total, ago, rssi=None):
    return WeightReading.objects.create(device=device, weight=Decimal(str(total)), unit='kg',
                                        rssi_dbm=rssi, received_at=timezone.now() - ago)


# ── Readings ─────────────────────────────────────────────────────────────────

def test_readings_are_paged_newest_first_within_the_range(staff, site):
    for h in range(30):
        read(site, 40 - h * 0.1, timedelta(hours=h, minutes=1))
    read(site, 45, timedelta(days=10))  # outside the 7-day window
    url = reverse('admin-site-readings', args=[site.pk])
    first = staff.get(url, {'range': '7d', 'page': 1, 'page_size': 25}).data
    assert (first['count'], first['total'], len(first['results'])) == (30, 31, 25)
    assert first['results'][0]['weight_kg'] == 40.0
    assert (first['results'][0]['gas_kg'], first['results'][0]['gas_pct']) == (25.0, 52)
    second = staff.get(url, {'range': '7d', 'page': 2, 'page_size': 25}).data
    assert len(second['results']) == 5
    assert staff.get(url, {'range': 'all'}).data['count'] == 31
    assert staff.get(url, {'range': '24h'}).data['count'] == 24


def test_scale_error_reading_has_no_gas(staff, site):
    read(site, -7.7, timedelta(minutes=5))
    row = staff.get(reverse('admin-site-readings', args=[site.pk])).data['results'][0]
    assert (row['scale_error'], row['gas_kg'], row['gas_pct'], row['weight_kg']) == (True, None, None, -7.7)


def test_csv_export(staff, site):
    read(site, 40, timedelta(hours=1), rssi=-68)
    read(site, -7.7, timedelta(minutes=5))
    read(site, 41, timedelta(days=40))  # outside 30 days
    resp = staff.get(reverse('admin-site-readings-export', args=[site.pk]), {'range': '30d'})
    assert resp.status_code == 200
    assert resp['Content-Type'].startswith('text/csv')
    assert 'cafe-kitchen-readings-30d.csv' in resp['Content-Disposition']
    rows = list(csv.reader(io.StringIO(resp.content.decode())))
    assert rows[0][:4] == ['Received (UTC)', 'Weight on scale (kg)', 'Gas left (kg)', 'Gas %']
    assert len(rows) == 3
    assert rows[1][1:5] == ['-7.7', '', '', 'yes']
    assert rows[2][1:6] == ['40.0', '25.0', '52', '', '-68']


def test_readings_and_export_are_staff_only(owner, site):
    client = auth_client_for(owner)
    assert client.get(reverse('admin-site-readings', args=[site.pk])).status_code == 403
    assert client.get(reverse('admin-site-readings-export', args=[site.pk])).status_code == 403
    assert client.get(reverse('admin-site-levels', args=[site.pk])).status_code == 403


# ── Chart ────────────────────────────────────────────────────────────────────

def test_level_series_thins_and_leaves_gaps_for_scale_errors(site):
    now = timezone.now()
    for i in range(1000):
        read(site, 40, timedelta(minutes=5 * i + 1))
    read(site, 70, timedelta(seconds=30))  # impossible, the latest
    points = level_series(site, now - timedelta(days=7), timezone.now(), max_points=100)
    assert 80 <= len(points) <= 101  # every 11th of 1,001, plus the latest
    assert points[-1][1] is None
    assert points[0][1] == 52


def test_levels_endpoint(staff, site):
    read(site, 25, timedelta(hours=2))
    read(site, 40, timedelta(days=3))
    data = staff.get(reverse('admin-site-levels', args=[site.pk]), {'range': '24h'}).data
    assert [p[1] for p in data['points']] == [21]
    week = staff.get(reverse('admin-site-levels', args=[site.pk]), {'range': '7d'}).data['points']
    assert [p[1] for p in week] == [52, None, 21]  # the 3-day silence is a break, not a slope


# ── Usage ────────────────────────────────────────────────────────────────────

def test_scale_errors_never_count_as_gas_used(site):
    read(site, 40, timedelta(hours=3))
    read(site, -7.7, timedelta(hours=2))  # would be a 47.7 kg "drop"
    read(site, 39, timedelta(hours=1))
    assert sum(d['kg'] for d in daily_consumption(site, days=2)) == pytest.approx(1.0)


def test_site_page_has_usage_days_left_and_todays_signal(staff, site):
    for d in range(7, 0, -1):
        read(site, 15 + d * 2 + 2, timedelta(days=d), rssi=-70)  # 2 kg a day
    read(site, 25, timedelta(minutes=10), rssi=-66)
    read(site, 25, timedelta(minutes=5), rssi=-68)
    data = staff.get(reverse('admin-site-detail', args=[site.pk])).data
    assert data['kg_per_day'] == pytest.approx(1.71, abs=0.3)
    assert data['est_days_left'] is not None
    assert data['rssi_today_max'] == -66
    assert data['rssi_today_min'] in (-68, -70)


def test_offline_site_has_no_days_left(staff, site):
    read(site, 40, timedelta(days=2))
    read(site, 25, timedelta(hours=5))
    data = staff.get(reverse('admin-site-detail', args=[site.pk])).data
    assert data['status'] == 'offline'
    assert data['est_days_left'] is None


# ── Billing and creating a site ──────────────────────────────────────────────

def test_subscriptions_carry_dates(staff, owner, site):
    paid = timezone.now() - timedelta(days=3)
    Subscription.objects.create(user=owner, device=site, is_active=True, last_payment_date=paid,
                                subscription_length=2)
    data = staff.get(reverse('admin-subscriptions')).data[str(site.pk)]
    assert data['status'] == 'active'
    assert data['startedAt'] and data['endsAt'] is None and data['swapAddonEndsAt'] is None
    assert data['monitoringMonths'] == 2


def test_create_site_for_a_client_returns_its_key(staff, owner):
    resp = staff.post(reverse('admin-site-list'), {
        'name': 'Smith House – Kitchen', 'location': 'Cape Town, SA', 'device_id': None,
        'owner': owner.pk, 'tare_kg': '14.00', 'full_gas_kg': '19.00',
    }, format='json')
    assert resp.status_code == 201, resp.data
    assert len(resp.data['api_key']) == 64
    assert resp.data['owner_email'] == owner.email
    assert resp.data['status'] == 'offline'  # no readings yet
