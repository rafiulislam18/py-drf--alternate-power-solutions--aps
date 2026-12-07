"""
Site-level domain logic.

A "site" is the dashboard's view of a ScaleDevice: the raw scale weights are
turned into gas-remaining figures using the device's cylinder profile
(``tare_kg`` / ``full_gas_kg``), plus connectivity and consumption stats.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from .models import WeightReading

# Days of history used to estimate the remaining-days figure.
ESTIMATE_WINDOW_DAYS = 7

# Site statuses (the same rules for the client dashboard, the admin panel and
# the low-gas alerts). Device problems come first so old data never shows as a
# gas level: a scale error wins over offline, offline wins over the gas %.
OK = 'ok'
LOW = 'low'
CRITICAL = 'critical'
OFFLINE = 'offline'
SCALE_ERROR = 'scale_error'

# A reading this far below the tare (kg) or above a full cylinder can't be right.
SCALE_ERROR_BELOW_TARE_KG = 0.5
SCALE_ERROR_ABOVE_FULL_KG = 2.0

_TO_KG = {
    WeightReading.KILOGRAMS: Decimal('1'),
    WeightReading.GRAMS: Decimal('0.001'),
    WeightReading.POUNDS: Decimal('0.45359237'),
}


def to_kg(weight, unit):
    """Normalise a reading's weight to kilograms as a float."""
    return float(Decimal(weight) * _TO_KG[unit])


def offline_after():
    """A site with no reading for this long is offline (GAS_GUARD_OFFLINE_AFTER_HOURS)."""
    return timedelta(hours=settings.GAS_GUARD_OFFLINE_AFTER_HOURS)


def site_health(device, latest, now=None):
    """
    A site's status from its latest reading, the same everywhere:

    1. Scale error: the reading is more than 0.5 kg under the tare, or more than
       2 kg over a full cylinder. Wins over offline (a stale impossible reading
       is still a scale error).
    2. Offline: no reading for ``offline_after()`` (or none at all).
    3. Otherwise the gas %: critical at/below the critical threshold (10%), low
       at/below the low one (30%), else ok.

    Offline and scale error sites carry no gas figures (``gasKg`` / ``gasPct``
    are None), so nothing downstream can show a level, an alert or a refill
    from old or impossible data. ``weightKg`` is what the scale last reported.
    """
    now = now or timezone.now()
    if latest is None:
        return {'status': OFFLINE, 'weightKg': None, 'gasKg': None, 'gasPct': None, 'lastReadingAt': None}

    weight = to_kg(latest.weight, latest.unit)
    tare = float(device.tare_kg)
    full = float(device.full_gas_kg)
    gas = weight - tare
    health = {
        'status': None,
        'weightKg': round(weight, 2),
        'gasKg': None,
        'gasPct': None,
        'lastReadingAt': latest.received_at.isoformat(),
    }
    if gas < -SCALE_ERROR_BELOW_TARE_KG or gas > full + SCALE_ERROR_ABOVE_FULL_KG:
        health['status'] = SCALE_ERROR
    elif now - latest.received_at > offline_after():
        health['status'] = OFFLINE
    else:
        gas = min(max(gas, 0.0), full)  # within the scale's slack of empty / full
        pct = round(gas / full * 100) if full > 0 else 0
        if pct <= settings.GAS_GUARD_CRITICAL_GAS_THRESHOLD_PCT:
            health['status'] = CRITICAL
        elif pct <= settings.GAS_GUARD_LOW_GAS_THRESHOLD_PCT:
            health['status'] = LOW
        else:
            health['status'] = OK
        health['gasKg'] = round(gas, 2)
        health['gasPct'] = pct
    return health


def has_gas_level(health):
    """True when the status is a real gas level (ok / low / critical)."""
    return health['status'] in (OK, LOW, CRITICAL)


def site_payload(device, *, include_estimate, now=None):
    """
    Serialize a ScaleDevice into the Site shape the frontend consumes.

    ``include_estimate`` gates the subscriber-only ``estDaysLeft`` figure.
    ``status`` / ``gasKg`` / ``gasPct`` come from ``site_health``; the UI shows
    those, never a level worked out from ``latest`` itself.
    """
    now = now or timezone.now()
    latest = device.readings.first()  # model ordering puts newest first
    health = site_health(device, latest, now)

    if latest is not None:
        latest_data = {
            'at': latest.received_at.isoformat(),
            'totalKg': round(to_kg(latest.weight, latest.unit), 2),
        }
        connectivity = {
            'online': now - latest.received_at <= offline_after(),
            'rssiDbm': latest.rssi_dbm,
            'lastSeen': latest.received_at.isoformat(),
        }
    else:
        # No readings yet — report an empty cylinder rather than hiding the
        # site, so a freshly paired device is visible (and flagged) right away.
        latest_data = {
            'at': device.created_at.isoformat(),
            'totalKg': float(device.tare_kg),
        }
        connectivity = {
            'online': False,
            'rssiDbm': None,
            'lastSeen': device.created_at.isoformat(),
        }

    est_days = None
    if include_estimate and has_gas_level(health):
        est_days = estimate_days_left(device, latest, now)

    return {
        'id': str(device.pk),
        'name': device.name or device.device_id or f'Site {device.pk}',
        'tareKg': float(device.tare_kg),
        'fullGasKg': float(device.full_gas_kg),
        'latest': latest_data,
        'connectivity': connectivity,
        'estDaysLeft': est_days,
        'status': health['status'],
        'gasKg': health['gasKg'],
        'gasPct': health['gasPct'],
        'lastReadingAt': health['lastReadingAt'],
        'offlineAfterHours': settings.GAS_GUARD_OFFLINE_AFTER_HOURS,
    }


def daily_consumption(device, days=30, now=None):
    """
    Per-day gas consumption (kg) over the trailing ``days`` days.

    Consumption is the sum of weight *drops* between consecutive readings;
    increases are refills and are ignored. Days without data report 0 so the
    chart always covers the full window.
    """
    now = now or timezone.now()
    start = now - timedelta(days=days)

    readings = list(
        device.readings.filter(received_at__gte=start)
        .order_by('received_at')
        .values_list('weight', 'unit', 'received_at')
    )

    per_day = {}
    for (prev_w, prev_u, _), (cur_w, cur_u, cur_at) in zip(readings, readings[1:]):
        drop = to_kg(prev_w, prev_u) - to_kg(cur_w, cur_u)
        if drop > 0:
            day = timezone.localdate(cur_at)
            per_day[day] = per_day.get(day, 0.0) + drop

    today = timezone.localdate(now)
    return [
        {
            'date': (today - timedelta(days=offset)).isoformat(),
            'kg': round(per_day.get(today - timedelta(days=offset), 0.0), 2),
        }
        for offset in range(days - 1, -1, -1)
    ]


def fleet_daily_consumption(devices, days=30, now=None):
    """Per-day consumption summed across ``devices`` (the dashboard chart)."""
    now = now or timezone.now()
    totals = {}
    for device in devices:
        for day in daily_consumption(device, days=days, now=now):
            totals[day['date']] = totals.get(day['date'], 0.0) + day['kg']
    return [
        {'date': date, 'kg': round(kg, 2)}
        for date, kg in sorted(totals.items())
    ]


def estimate_days_left(device, latest, now):
    """
    Days of gas left at the recent burn rate, or None when there is no
    usage history to extrapolate from.
    """
    gas_kg = max(to_kg(latest.weight, latest.unit) - float(device.tare_kg), 0.0)
    recent = daily_consumption(device, days=ESTIMATE_WINDOW_DAYS, now=now)
    total_used = sum(day['kg'] for day in recent)
    if total_used <= 0:
        return None
    return round(gas_kg / (total_used / ESTIMATE_WINDOW_DAYS))
