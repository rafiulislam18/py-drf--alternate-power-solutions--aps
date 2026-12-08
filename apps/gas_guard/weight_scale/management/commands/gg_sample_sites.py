"""
Sample Gas Guard sites for local testing — LOCAL ONLY.

Gives one account nine sample sites covering every status (OK, Low, Critical,
Offline, Scale error, Deactivated) and subscription state (Active, Payment
overdue, Cancelled, None), each with 30 days of readings every 15 minutes
(meal-time use, refills). Readings stop when it runs, so the sites turn Offline
after GAS_GUARD_OFFLINE_AFTER_HOURS: run it again to refresh them.

    python manage.py gg_sample_sites --email you@example.com
    python manage.py gg_sample_sites --email you@example.com --delete

Safety:
- Refuses to run unless GAS_GUARD_ALLOW_SAMPLE_DATA is True (.env, default
  False). Set it only on a developer PC, never on the live server. There is no
  override flag.
- Only ever creates, resets or deletes its OWN sites: the exact device IDs in
  SAMPLE_DEVICE_IDS (fixed prefix "sample-": "sample-kitchen", …). No other
  site is touched, whatever its name or owner.
- The subscriptions it makes are not real PayFast ones (fake tokens), and the
  low-gas alert latches are pre-set, so the hourly check sends nothing for them.
"""

import random
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.gas_guard.alerts.models import LowGasAlertEvent, LowGasAlertState
from apps.gas_guard.subscription.models import Subscription
from apps.gas_guard.users.models import GasGuardUser
from apps.gas_guard.weight_scale.models import ScaleDevice, WeightReading
from apps.gas_guard.weight_scale.services import recent_readings, report_interval, site_health

STEP = timedelta(minutes=15)
DAYS = 30

# Most sample scales report every 15 minutes; this one saves battery and reports
# every 2 hours, so it stays online for 4.5 h without a reading (2 × 2 h + 30 min).
REPORT_EVERY = {'office': timedelta(hours=2)}

# Share of a day's gas used in each hour (meal times).
HOURLY = {6: .05, 7: .14, 8: .06, 12: .1, 13: .12, 17: .08, 18: .2, 19: .17, 20: .06}

# key, name, location, tare kg, full gas kg, kg/day, gas now kg, hours silent,
# impossible last weight (scale error), rssi, subscription, active, weekend only
SITES = [
    ('kitchen', 'Home – Kitchen stove', 'Rondebosch, Cape Town', 14, 19, 0.5, 12.9, 0, None, -61, 'active', True, False),
    ('braai', 'Home – Patio braai', 'Rondebosch, Cape Town', 9, 9, 0.35, 2.2, 0, None, -69, 'none', True, True),
    ('cafe', 'Café – Kitchen', 'Woodstock, Cape Town', 39, 48, 1.7, 4.3, 0, None, -63, 'active', True, False),
    ('flat3', 'Flat 3 – Stove', 'Mowbray, Cape Town', 9, 9, 0.3, 0.63, 0, None, -71, 'cancelled', True, False),
    ('office', 'Office – Kettle stove', 'Wynberg, Cape Town', 9, 9, 0.2, 5.0, 3, None, -66, 'active', True, False),
    ('cottage', 'Guest cottage – Heater', 'Constantia, Cape Town', 14, 19, 0.6, 9.5, 24 * 21, None, -78, 'none', True, False),
    ('bakery', 'Bakery – Oven', 'Bo-Kaap, Cape Town', 39, 48, 2.4, 20.0, 0, 101.3, -64, 'overdue', True, False),
    ('stove2', 'House – 2nd Stove', 'Sea Point, Cape Town', 14, 19, 0.4, 6.0, 24 * 21, -7.7, -70, 'none', True, False),
    ('depot', 'Old depot – Spare cylinder', 'Paarden Eiland, Cape Town', 9, 9, 0.1, 0.36, 0, None, -70, 'none', False, False),
]

# The only sites this command ever touches.
SAMPLE_DEVICE_IDS = [f'sample-{site[0]}' for site in SITES]

PAID_DAYS_AGO = {'active': 12, 'overdue': 40, 'cancelled': 50}
MONTHS_PAID = {'active': 5, 'overdue': 3, 'cancelled': 3}


def sample_sites():
    """This command's own sites (by exact device ID), never any other."""
    return ScaleDevice.objects.filter(device_id__in=SAMPLE_DEVICE_IDS)


def _usage(t, per_day, weekend_only, rng):
    """kg used in the 15-min slot starting at local time t."""
    if weekend_only and t.weekday() < 5:
        return 0.0
    share = HOURLY.get(t.hour, 0.0)
    if weekend_only:
        share = share * 3.5 if t.hour >= 17 else 0.0
    return per_day * share / 4 * rng.uniform(0.6, 1.4)


def _readings(device, tare, full, per_day, gas_now, start, end, rssi, weekend, rng, every=STEP):
    """Walk back from the last reading to ``start``, adding the gas used; where
    that would overfill the cylinder, a refill happened. A reading every
    ``every`` (the gas is still worked out per 15 minutes)."""
    t, gas, rows = end, gas_now, []
    while t >= start:
        if (end - t) % every == timedelta(0):
            rows.append(WeightReading(
                device=device, unit='kg', rssi_dbm=rssi + rng.randint(-2, 2),
                weight=Decimal(str(round(tare + gas + rng.uniform(-0.002, 0.002), 3))),
                received_at=t,
            ))
        gas += _usage(timezone.localtime(t - STEP), per_day, weekend, rng)
        if gas > full * 0.99:
            gas = rng.uniform(0.08, 0.18) * full  # before the refill
        t -= STEP
    return rows


def _alert_events(device, rows, tare, full, notified):
    """The low / almost-empty / refill events the hourly check would have
    logged for these readings (checked once an hour, scale errors skipped)."""
    events, low, critical, next_check = [], False, False, None
    for r in sorted(rows, key=lambda r: r.received_at):
        if next_check and r.received_at < next_check:
            continue
        next_check = r.received_at + timedelta(hours=1)
        gas = float(r.weight) - tare
        if gas < -0.5 or gas > full + 2:
            continue
        pct = round(min(max(gas, 0), full) / full * 100)
        kind = None
        if pct <= 10 and not critical:
            kind, low, critical = 'critical', True, True
        elif pct <= 30 and not low:
            kind, low = 'low', True
        elif pct > 30 and low:
            kind, low, critical = 'refill', False, False
        elif pct > 10 and critical:
            critical = False
        if kind:
            events.append(LowGasAlertEvent(device=device, kind=kind, pct=pct,
                                           owner_notified=notified, created_at=r.received_at))
    return events


class Command(BaseCommand):
    help = 'LOCAL ONLY: create or reset nine sample Gas Guard sites for one account (--delete removes them).'

    def add_arguments(self, parser):
        parser.add_argument('--email', required=True, help='The Gas Guard account that owns the sample sites.')
        parser.add_argument('--delete', action='store_true', help='Remove the sample sites instead.')

    def handle(self, *args, email, delete, **options):
        if settings.GAS_GUARD_ALLOW_SAMPLE_DATA is not True:
            raise CommandError(
                'Refusing to run: GAS_GUARD_ALLOW_SAMPLE_DATA is not True. This command is for '
                'a developer PC only; never set GAS_GUARD_ALLOW_SAMPLE_DATA on the live server.'
            )
        try:
            owner = GasGuardUser.objects.get(email__iexact=email)
        except GasGuardUser.DoesNotExist:
            raise CommandError(f'No Gas Guard account with the email {email}.')

        with transaction.atomic():
            removed = sample_sites().count()
            sample_sites().delete()  # cascades to their readings, subscriptions, latches
            if delete:
                self._sync_tier(owner)
                self.stdout.write(self.style.SUCCESS(f'Removed {removed} sample site(s).'))
                return
            self._create(owner)
            self._sync_tier(owner)

    def _create(self, owner):
        now = timezone.now()
        rng = random.Random(42)
        for (key, name, location, tare, full, per_day, gas_now, silent_h, bad_weight,
             rssi, sub, active, weekend) in SITES:
            device = ScaleDevice.objects.create(
                device_id=f'sample-{key}', name=name, location=location, owner=owner,
                tare_kg=Decimal(tare), full_gas_kg=Decimal(full), is_active=active,
            )
            rows = _readings(device, tare, full, per_day, gas_now, now - timedelta(days=DAYS),
                             now - timedelta(hours=silent_h), rssi, weekend, rng,
                             REPORT_EVERY.get(key, STEP))
            if bad_weight is not None:
                # The last day of readings: the scale reports an impossible weight.
                for r in rows[:96]:
                    r.weight = Decimal(str(round(bad_weight + rng.uniform(-0.05, 0.05), 3)))
            WeightReading.objects.bulk_create(rows, batch_size=2000)
            if active:
                LowGasAlertEvent.objects.bulk_create(
                    _alert_events(device, rows, tare, full, notified=sub in ('active', 'overdue'))
                )

            if sub != 'none':
                Subscription.objects.create(
                    user=owner, device=device, is_active=sub in ('active', 'overdue'),
                    subscription_length=MONTHS_PAID[sub],
                    last_payment_date=now - timedelta(days=PAID_DAYS_AGO[sub]),
                    payfast_token=None if sub == 'cancelled' else f'sample-token-{key}',
                )

            # Pre-set the alert latches so the hourly check sends nothing for them.
            recent = recent_readings(device)
            health = site_health(device, recent[0] if recent else None, now, interval=report_interval(recent))
            LowGasAlertState.objects.create(
                device=device,
                is_active=health['status'] in ('low', 'critical'),
                is_critical=health['status'] == 'critical',
                last_pct=health['gasPct'],
            )
            self.stdout.write(f"{name}: {health['status']}, {len(rows)} readings, subscription {sub}")
        self.stdout.write(self.style.SUCCESS(f'Created {len(SITES)} sample sites for {owner.email}.'))

    @staticmethod
    def _sync_tier(owner):
        """Keep the account-wide tier in step with its subscriptions (the app's own
        rule); an account without any subscription row is left as it is."""
        any_sub = Subscription.objects.filter(user=owner).first()
        if any_sub is not None:
            any_sub.sync_user_tier()
