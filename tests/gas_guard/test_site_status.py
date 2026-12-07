"""
Tests for a site's status (services.site_health), the same everywhere:

1. Scale error: reading − tare < −0.5 kg, or > full gas + 2 kg (wins over offline).
2. Offline: no reading for GAS_GUARD_OFFLINE_AFTER_HOURS (default 2 h), or none at all.
3. Else the gas %: ≤10 critical, ≤30 low, else ok.

Offline and scale error sites carry no gas figures, no days-left estimate and
fire no low-gas alerts or refill emails. Deactivated sites are left out of the
client's list. Cylinder maths: tare 15 kg, full 48 kg → pct = (total − 15) / 48.
"""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.gas_guard.alerts.models import LowGasAlertState
from apps.gas_guard.alerts.tasks import check_low_gas
from apps.gas_guard.subscription.models import Subscription
from apps.gas_guard.users.models import GasGuardUser
from apps.gas_guard.weight_scale.models import ScaleDevice, WeightReading
from apps.gas_guard.weight_scale.services import site_health, site_payload

from .conftest import auth_client_for

pytestmark = pytest.mark.django_db

SITES = '/gas-guard/weight-scale/sites/'


@pytest.fixture(autouse=True)
def levels(settings):
    settings.GAS_GUARD_LOW_GAS_THRESHOLD_PCT = 30
    settings.GAS_GUARD_CRITICAL_GAS_THRESHOLD_PCT = 10
    settings.GAS_GUARD_OFFLINE_AFTER_HOURS = 2
    settings.EMAIL_RECIPIENT = 'info@aps.example'


@pytest.fixture
def owner():
    u = GasGuardUser(email='owner@example.com', tier=GasGuardUser.Tier.SUBSCRIBED)
    u.set_password('x')
    u.save()
    return u


@pytest.fixture
def site(owner):
    device = ScaleDevice.objects.create(device_id='dev-1', name='Kitchen', owner=owner,
                                        tare_kg=Decimal('15.00'), full_gas_kg=Decimal('48.00'))
    Subscription.objects.create(user=owner, device=device, is_active=True)
    return device


def read(device, total_kg, ago=timedelta(0)):
    return WeightReading.objects.create(device=device, weight=Decimal(total_kg), unit='kg',
                                        received_at=timezone.now() - ago)


def status_of(device):
    return site_health(device, device.readings.first())


# ── The rules ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('total,status,pct', [
    ('45.0', 'ok', 62),
    ('30.5', 'ok', 32),
    ('29.5', 'low', 30),          # 14.5 / 48 = 30.2%, rounds to 30: at the line is low
    ('25.0', 'low', 21),
    ('19.8', 'critical', 10),     # 4.8 / 48 = 10.0%
    ('15.0', 'critical', 0),      # empty cylinder
])
def test_gas_levels(site, total, status, pct):
    read(site, total)
    health = status_of(site)
    assert (health['status'], health['gasPct']) == (status, pct)


def test_within_the_scales_slack_is_a_real_level(site):
    read(site, '14.6')  # 0.4 kg under the tare: scale noise, read as empty
    assert (status_of(site)['status'], status_of(site)['gasPct'], status_of(site)['gasKg']) == ('critical', 0, 0.0)
    read(site, '64.5')  # 1.5 kg over a full cylinder: read as full
    assert (status_of(site)['status'], status_of(site)['gasPct']) == ('ok', 100)


@pytest.mark.parametrize('total', ['14.4', '-7.7', '65.1', '200.0'])
def test_impossible_weights_are_scale_errors(site, total):
    read(site, total)
    health = status_of(site)
    assert health['status'] == 'scale_error'
    assert health['gasPct'] is None and health['gasKg'] is None
    assert health['weightKg'] == float(total)  # shown as "X kg on scale"


def test_no_reading_for_two_hours_is_offline(site):
    read(site, '25.0', ago=timedelta(hours=2, minutes=1))
    health = status_of(site)
    assert health['status'] == 'offline'
    assert health['gasPct'] is None and health['gasKg'] is None


def test_just_under_two_hours_is_still_online(site):
    read(site, '25.0', ago=timedelta(hours=1, minutes=59))
    assert status_of(site)['status'] == 'low'


def test_offline_window_is_a_setting(site, settings):
    read(site, '25.0', ago=timedelta(hours=3))
    assert status_of(site)['status'] == 'offline'
    settings.GAS_GUARD_OFFLINE_AFTER_HOURS = 4
    assert status_of(site)['status'] == 'low'


def test_scale_error_wins_over_offline(site):
    read(site, '-7.7', ago=timedelta(weeks=3))
    assert status_of(site)['status'] == 'scale_error'


def test_no_readings_is_offline(site):
    health = status_of(site)
    assert health == {'status': 'offline', 'weightKg': None, 'gasKg': None,
                      'gasPct': None, 'lastReadingAt': None}


# ── The client's site payload ────────────────────────────────────────────────

def test_payload_carries_the_status(site):
    read(site, '25.0')
    payload = site_payload(site, include_estimate=False)
    assert (payload['status'], payload['gasPct'], payload['gasKg']) == ('low', 21, 10.0)
    assert payload['offlineAfterHours'] == 2
    assert payload['connectivity']['online'] is True


@pytest.mark.parametrize('total,ago', [('25.0', timedelta(hours=5)), ('-7.7', timedelta(0))])
def test_payload_has_no_level_or_estimate_for_device_problems(site, total, ago):
    read(site, '40.0', ago=ago + timedelta(days=1))  # history to estimate from
    read(site, total, ago=ago)
    with patch('apps.gas_guard.weight_scale.services.estimate_days_left', return_value=9) as est:
        payload = site_payload(site, include_estimate=True)
    assert payload['status'] in ('offline', 'scale_error')
    assert payload['gasPct'] is None and payload['gasKg'] is None
    assert payload['estDaysLeft'] is None
    est.assert_not_called()


def test_no_readings_payload_has_no_last_reading(site):
    payload = site_payload(site, include_estimate=True)
    assert payload['status'] == 'offline'
    assert payload['lastReadingAt'] is None


def test_sites_endpoint_returns_status_and_leaves_out_deactivated(owner, site):
    read(site, '-7.7')
    off = ScaleDevice.objects.create(device_id='dev-2', name='Old', owner=owner, is_active=False)
    read(off, '20.0')
    resp = auth_client_for(owner).get(SITES)
    assert resp.status_code == 200
    assert [(s['name'], s['status']) for s in resp.data] == [('Kitchen', 'scale_error')]


def test_admin_site_carries_the_status(site):
    staff = GasGuardUser(email='staff@example.com', is_staff=True)
    staff.set_password('x')
    staff.save()
    read(site, '19.0', ago=timedelta(hours=3))
    resp = auth_client_for(staff).get(reverse('admin-site-detail', args=[site.pk]))
    assert resp.status_code == 200
    assert (resp.data['status'], resp.data['gas_pct'], resp.data['weight_kg']) == ('offline', None, 19.0)
    assert resp.data['offline_after_hours'] == 2


# ── Alerts ───────────────────────────────────────────────────────────────────

@pytest.fixture
def emails():
    with patch('apps.gas_guard.alerts.tasks.send_low_gas_email', return_value=True) as mail, \
            patch('apps.gas_guard.alerts.tasks.queue_low_gas_push') as push:
        yield mail, push


def check():
    return check_low_gas.apply().get()


def test_offline_low_site_gets_no_alert(site, emails):
    mail, push = emails
    read(site, '19.0', ago=timedelta(hours=3))  # 8%, but 3 h old
    check()
    assert mail.call_count == 0 and push.call_count == 0
    assert not LowGasAlertState.objects.filter(device=site, is_active=True).exists()


def test_scale_error_gets_no_alert(site, emails):
    mail, push = emails
    read(site, '-7.7')
    check()
    assert mail.call_count == 0 and push.call_count == 0


def test_scale_error_after_low_sends_no_refill_email(site, emails):
    mail, _ = emails
    read(site, '25.0')
    check()  # low alert
    assert mail.call_count == 1
    read(site, '70.0')  # more than a full cylinder: not a refill
    check()
    assert mail.call_count == 1
    assert LowGasAlertState.objects.get(device=site).is_active is True  # latch kept


def test_going_offline_keeps_the_latch_and_coming_back_low_stays_quiet(site, emails):
    mail, _ = emails
    read(site, '25.0', ago=timedelta(hours=1))
    check()  # low alert
    WeightReading.objects.filter(device=site).update(received_at=timezone.now() - timedelta(hours=5))
    check()  # offline: no refill email
    read(site, '24.0')  # back online, still low
    check()
    assert mail.call_count == 1


def test_offline_site_alerts_once_it_reports_low_again(site, emails):
    mail, _ = emails
    read(site, '25.0', ago=timedelta(hours=5))
    check()
    assert mail.call_count == 0
    read(site, '25.0')
    check()
    assert mail.call_count == 1
