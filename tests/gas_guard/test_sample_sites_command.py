"""
Tests for ``gg_sample_sites`` (local-only sample data): it refuses to run when
DEBUG is False unless --force is passed, and it only ever creates, resets or
deletes its own sample sites (exact device IDs), never any other site.
"""

from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.gas_guard.subscription.models import Subscription
from apps.gas_guard.users.models import GasGuardUser
from apps.gas_guard.weight_scale.management.commands.gg_sample_sites import SAMPLE_DEVICE_IDS
from apps.gas_guard.weight_scale.models import ScaleDevice, WeightReading

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner():
    u = GasGuardUser(email='me@example.com')
    u.set_password('x')
    u.save()
    return u


@pytest.fixture
def real_sites(owner):
    """Real sites, including one whose device ID merely starts with "sample-"."""
    sites = [
        ScaleDevice.objects.create(device_id='esp32-real', name='Real kitchen', owner=owner),
        ScaleDevice.objects.create(device_id='sample-real-customer', name='Customer', owner=owner),
        ScaleDevice.objects.create(device_id=None, name='Home – Kitchen stove', owner=owner),
    ]
    for s in sites:
        WeightReading.objects.create(device=s, weight=Decimal('40.0'), unit='kg', received_at=timezone.now())
    Subscription.objects.create(user=owner, device=sites[0], is_active=True)
    return sites


def run(*args):
    call_command('gg_sample_sites', *args)


def test_refuses_when_debug_is_off(settings, owner):
    settings.DEBUG = False
    with pytest.raises(CommandError, match='DEBUG is False'):
        run('--email', owner.email)
    assert not ScaleDevice.objects.exists()


def test_force_runs_when_debug_is_off(settings, owner):
    settings.DEBUG = False
    run('--email', owner.email, '--force')
    assert ScaleDevice.objects.count() == len(SAMPLE_DEVICE_IDS)


def test_creates_every_status(settings, owner):
    settings.DEBUG = True
    run('--email', owner.email)
    statuses = {d.device_id: d for d in ScaleDevice.objects.filter(owner=owner)}
    assert sorted(statuses) == sorted(SAMPLE_DEVICE_IDS)
    assert statuses['sample-depot'].is_active is False
    assert Subscription.objects.filter(device__device_id='sample-cafe', is_active=True).exists()


def test_reset_and_delete_leave_real_sites_alone(settings, owner, real_sites):
    settings.DEBUG = True
    run('--email', owner.email)
    run('--email', owner.email)  # reset: same nine, not eighteen
    assert ScaleDevice.objects.filter(device_id__in=SAMPLE_DEVICE_IDS).count() == len(SAMPLE_DEVICE_IDS)

    run('--email', owner.email, '--delete')
    assert not ScaleDevice.objects.filter(device_id__in=SAMPLE_DEVICE_IDS).exists()
    left = ScaleDevice.objects.order_by('pk')
    assert [d.pk for d in left] == [s.pk for s in real_sites]
    assert all(d.readings.count() == 1 for d in left)
    assert Subscription.objects.filter(device=real_sites[0], is_active=True).exists()


def test_unknown_email_is_refused(settings):
    settings.DEBUG = True
    with pytest.raises(CommandError, match='No Gas Guard account'):
        run('--email', 'nobody@example.com')
