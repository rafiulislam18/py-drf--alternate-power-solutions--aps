"""
Tests for the admin overview's data: each site's billing state (active /
overdue / cancelled / none, the same 35-day rule as the APS Subscriptions page)
and the latest reading's signal and battery on the admin site list.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.gas_guard.subscription.models import Subscription, billing_status
from apps.gas_guard.users.models import GasGuardUser
from apps.gas_guard.weight_scale.models import ScaleDevice, WeightReading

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


def new_site(owner, key):
    return ScaleDevice.objects.create(device_id=key, name=key.title(), owner=owner,
                                      tare_kg=Decimal('15.00'), full_gas_kg=Decimal('48.00'))


def sub(owner, device, **fields):
    return Subscription.objects.create(user=owner, device=device, **fields)


# ── billing_status ───────────────────────────────────────────────────────────

def test_no_subscription_is_none():
    assert billing_status(None) == 'none'


def test_paid_recently_is_active(owner):
    s = sub(owner, new_site(owner, 'a'), is_active=True,
            last_payment_date=timezone.now() - timedelta(days=34))
    assert billing_status(s) == 'active'


def test_no_payment_for_35_days_is_overdue(owner):
    s = sub(owner, new_site(owner, 'a'), is_active=True,
            last_payment_date=timezone.now() - timedelta(days=35, minutes=1))
    assert billing_status(s) == 'overdue'


def test_before_the_first_payment_counts_from_creation(owner):
    s = sub(owner, new_site(owner, 'a'), is_active=True)
    assert billing_status(s) == 'active'
    Subscription.objects.filter(pk=s.pk).update(created_at=timezone.now() - timedelta(days=40))
    s.refresh_from_db()
    assert billing_status(s) == 'overdue'


def test_inactive_after_paying_is_cancelled(owner):
    s = sub(owner, new_site(owner, 'a'), is_active=False, subscription_length=3,
            last_payment_date=timezone.now() - timedelta(days=50))
    assert billing_status(s) == 'cancelled'


def test_checkout_never_paid_is_none(owner):
    s = sub(owner, new_site(owner, 'a'), is_active=False)
    assert billing_status(s) == 'none'


# ── The admin site list ──────────────────────────────────────────────────────

def test_admin_list_carries_billing_signal_and_battery(owner, staff):
    paid = new_site(owner, 'paid')
    sub(owner, paid, is_active=True, last_payment_date=timezone.now() - timedelta(days=40))
    WeightReading.objects.create(device=paid, weight=Decimal('40.0'), unit='kg', rssi_dbm=-68,
                                 battery_voltage=Decimal('3.71'), received_at=timezone.now())
    new_site(owner, 'bare')
    resp = staff.get(reverse('admin-site-list'))
    assert resp.status_code == 200
    rows = {r['device_id']: r for r in resp.data}
    assert (rows['paid']['subscription'], rows['paid']['rssi_dbm'],
            rows['paid']['battery_voltage'], rows['paid']['reading_count']) == ('overdue', -68, 3.71, 1)
    assert (rows['bare']['subscription'], rows['bare']['rssi_dbm'],
            rows['bare']['status'], rows['bare']['reading_count']) == ('none', None, 'offline', 0)


def test_admin_list_lists_deactivated_sites_with_their_flag(owner, staff):
    off = new_site(owner, 'off')
    off.is_active = False
    off.save()
    resp = staff.get(reverse('admin-site-list'))
    assert [(r['device_id'], r['is_active']) for r in resp.data] == [('off', False)]


def test_admin_list_queries_stay_flat(owner, staff, django_assert_max_num_queries):
    for i in range(5):
        d = new_site(owner, f's{i}')
        sub(owner, d, is_active=True)
        WeightReading.objects.create(device=d, weight=Decimal('40.0'), unit='kg', received_at=timezone.now())
    # auth + list + prefetch, then one "latest reading" query per site
    with django_assert_max_num_queries(12):
        assert staff.get(reverse('admin-site-list')).status_code == 200


def test_admin_subscriptions_carry_the_status(owner, staff):
    d = new_site(owner, 'a')
    sub(owner, d, is_active=False, last_payment_date=timezone.now() - timedelta(days=50))
    resp = staff.get(reverse('admin-subscriptions'))
    assert resp.data[str(d.pk)]['status'] == 'cancelled'


def test_admin_list_is_staff_only(owner):
    assert auth_client_for(owner).get(reverse('admin-site-list')).status_code == 403
