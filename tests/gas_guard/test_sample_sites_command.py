"""
Tests for ``gg_sample_sites`` (local-only sample data): it refuses to run
unless GAS_GUARD_ALLOW_SAMPLE_DATA is True (DEBUG doesn't matter, and there is
no override flag), and it only ever creates, resets or deletes its own sample
sites (exact "sample-…" device IDs), never any other site.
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


@pytest.fixture
def allowed(settings):
    settings.GAS_GUARD_ALLOW_SAMPLE_DATA = True


@pytest.mark.parametrize('debug', [True, False])
def test_refuses_without_the_setting_whatever_debug_is(settings, owner, real_sites, debug):
    settings.DEBUG = debug
    settings.GAS_GUARD_ALLOW_SAMPLE_DATA = False
    for args in (('--email', owner.email), ('--email', owner.email, '--delete')):
        with pytest.raises(CommandError, match='GAS_GUARD_ALLOW_SAMPLE_DATA'):
            run(*args)
    assert ScaleDevice.objects.count() == len(real_sites)


def test_has_no_override_flag(settings, owner):
    settings.GAS_GUARD_ALLOW_SAMPLE_DATA = False
    with pytest.raises(CommandError):
        run('--email', owner.email, '--force')
    assert not ScaleDevice.objects.exists()


def test_runs_with_the_setting_even_when_debug_is_off(settings, owner, allowed):
    settings.DEBUG = False
    run('--email', owner.email)
    assert ScaleDevice.objects.count() == len(SAMPLE_DEVICE_IDS)


def test_creates_every_status(owner, allowed):
    run('--email', owner.email)
    statuses = {d.device_id: d for d in ScaleDevice.objects.filter(owner=owner)}
    assert sorted(statuses) == sorted(SAMPLE_DEVICE_IDS)
    assert statuses['sample-depot'].is_active is False
    assert Subscription.objects.filter(device__device_id='sample-cafe', is_active=True).exists()


def test_reset_and_delete_leave_real_sites_alone(owner, real_sites, allowed):
    run('--email', owner.email)
    run('--email', owner.email)  # reset: same nine, not eighteen
    assert ScaleDevice.objects.filter(device_id__in=SAMPLE_DEVICE_IDS).count() == len(SAMPLE_DEVICE_IDS)

    run('--email', owner.email, '--delete')
    assert not ScaleDevice.objects.filter(device_id__in=SAMPLE_DEVICE_IDS).exists()
    left = ScaleDevice.objects.order_by('pk')
    assert [d.pk for d in left] == [s.pk for s in real_sites]
    assert all(d.readings.count() == 1 for d in left)
    assert Subscription.objects.filter(device=real_sites[0], is_active=True).exists()


def test_unknown_email_is_refused(allowed):
    with pytest.raises(CommandError, match='No Gas Guard account'):
        run('--email', 'nobody@example.com')


# ── seed_demo sits behind the same switch ────────────────────────────────────

@pytest.mark.parametrize('debug', [True, False])
def test_seed_demo_refuses_without_the_setting(settings, debug):
    settings.DEBUG = debug
    settings.GAS_GUARD_ALLOW_SAMPLE_DATA = False
    with pytest.raises(CommandError, match='GAS_GUARD_ALLOW_SAMPLE_DATA'):
        call_command('seed_demo')
    assert not GasGuardUser.objects.exists()
    assert not ScaleDevice.objects.exists()


def test_seed_demo_runs_with_the_setting(allowed):
    call_command('seed_demo')
    assert GasGuardUser.objects.filter(email='admin@gmail.com').exists()
    assert ScaleDevice.objects.filter(device_id='esp32-paarl-01').exists()
