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


# Scales report every 15 minutes to every 2 hours (less often saves battery),
# so "offline" is per site: no reading for twice its usual gap plus some slack,
# never less than GAS_GUARD_OFFLINE_AFTER_HOURS.
INTERVAL_GAPS = 20  # the usual gap is the median of the last 20 gaps
MIN_INTERVAL_GAPS = 5  # fewer readings than this (a new site): use the minimum
OFFLINE_SLACK = timedelta(minutes=30)


def recent_readings(device):
    """The site's newest readings, newest first: enough to work out its interval."""
    return list(device.readings.all()[:INTERVAL_GAPS + 1])


def report_interval(readings):
    """
    How often the site usually reports: the median gap between ``readings``
    (newest first, as ``recent_readings`` returns them), or None with fewer than
    ``MIN_INTERVAL_GAPS`` gaps. The median ignores the odd long gap (an outage)
    or quick double reading.
    """
    times = [r.received_at for r in readings[:INTERVAL_GAPS + 1]]
    gaps = sorted(newer - older for newer, older in zip(times, times[1:]))
    if len(gaps) < MIN_INTERVAL_GAPS:
        return None
    mid = len(gaps) // 2
    return gaps[mid] if len(gaps) % 2 else (gaps[mid - 1] + gaps[mid]) / 2


def offline_after(interval=None):
    """
    A site with no reading for this long is offline: 2 × its usual interval +
    30 minutes, but never less than GAS_GUARD_OFFLINE_AFTER_HOURS (also used
    when the interval isn't known yet).
    """
    minimum = timedelta(hours=settings.GAS_GUARD_OFFLINE_AFTER_HOURS)
    if interval is None:
        return minimum
    return max(minimum, 2 * interval + OFFLINE_SLACK)


def site_offline_after(device):
    """``offline_after`` for a site, from its recent readings (one query)."""
    return offline_after(report_interval(recent_readings(device)))


def hours(delta):
    """A timedelta in hours, for the API (None stays None)."""
    return None if delta is None else round(delta.total_seconds() / 3600, 2)


def gas_from_weight(device, weight_kg):
    """
    ``(gas kg, gas %)`` for a scale weight with the device's cylinder profile,
    or None when the weight can't be right (a scale error: more than 0.5 kg
    under the tare, or more than 2 kg over a full cylinder). Within that slack
    the gas is clamped to empty / full.
    """
    full = float(device.full_gas_kg)
    gas = weight_kg - float(device.tare_kg)
    if gas < -SCALE_ERROR_BELOW_TARE_KG or gas > full + SCALE_ERROR_ABOVE_FULL_KG:
        return None
    gas = min(max(gas, 0.0), full)
    return round(gas, 2), (round(gas / full * 100) if full > 0 else 0)


def site_health(device, latest, now=None, *, interval=None):
    """
    A site's status from its latest reading, the same everywhere:

    1. Scale error: the reading is more than 0.5 kg under the tare, or more than
       2 kg over a full cylinder. Wins over offline (a stale impossible reading
       is still a scale error).
    2. Offline: no reading for ``offline_after(interval)`` (or none at all);
       ``interval`` is the site's ``report_interval`` (None: the minimum).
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
    level = gas_from_weight(device, weight)
    health = {
        'status': None,
        'weightKg': round(weight, 2),
        'gasKg': None,
        'gasPct': None,
        'lastReadingAt': latest.received_at.isoformat(),
    }
    if level is None:
        health['status'] = SCALE_ERROR
    elif now - latest.received_at > offline_after(interval):
        health['status'] = OFFLINE
    else:
        gas, pct = level
        if pct <= settings.GAS_GUARD_CRITICAL_GAS_THRESHOLD_PCT:
            health['status'] = CRITICAL
        elif pct <= settings.GAS_GUARD_LOW_GAS_THRESHOLD_PCT:
            health['status'] = LOW
        else:
            health['status'] = OK
        health['gasKg'] = gas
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
    recent = recent_readings(device)  # newest first
    latest = recent[0] if recent else None
    interval = report_interval(recent)
    health = site_health(device, latest, now, interval=interval)

    if latest is not None:
        latest_data = {
            'at': latest.received_at.isoformat(),
            'totalKg': round(to_kg(latest.weight, latest.unit), 2),
        }
        connectivity = {
            'online': now - latest.received_at <= offline_after(interval),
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
        'offlineAfterHours': hours(offline_after(interval)),
        'reportIntervalHours': hours(interval),
    }


def daily_consumption(device, days=30, now=None):
    """
    Per-day gas consumption (kg) over the trailing ``days`` days.

    Consumption is the sum of weight *drops* between consecutive readings;
    increases are refills and are ignored. Readings the scale got wrong (scale
    errors) are skipped, so an impossible weight never counts as gas used.
    Days without data report 0 so the chart always covers the full window.

    Scales report every 15 minutes to every 2 hours, so a drop is spread
    evenly over the time between its two readings (split at midnight), and the
    last reading before the window counts as its start. A drop across a long
    gap is real use, so it is kept, but spread out rather than landing on the
    day the scale came back.
    """
    now = now or timezone.now()
    per_day = _use_per_day(device, now - timedelta(days=days), now)
    today = timezone.localdate(now)
    return [
        {
            'date': (today - timedelta(days=offset)).isoformat(),
            'kg': round(per_day.get(today - timedelta(days=offset), 0.0), 2),
        }
        for offset in range(days - 1, -1, -1)
    ]


def _use_per_day(device, start, now):
    """Gas used per local day (unrounded kg) from ``start`` to ``now``; see ``daily_consumption``."""
    good = lambda rows: [  # noqa: E731 — (kg, at) for the readings the scale got right
        (kg, at)
        for kg, at in ((to_kg(w, u), at) for w, u, at in rows)
        if gas_from_weight(device, kg) is not None
    ]
    fields = ('weight', 'unit', 'received_at')
    before = good(
        device.readings.filter(received_at__lt=start).order_by('-received_at').values_list(*fields)[:5]
    )[:1]
    readings = before + good(
        device.readings.filter(received_at__gte=start, received_at__lte=now)
        .order_by('received_at')
        .values_list(*fields)
    )

    per_day = {}
    for (prev_kg, prev_at), (cur_kg, cur_at) in zip(readings, readings[1:]):
        drop = prev_kg - cur_kg
        if drop > 0:
            _spread(per_day, drop, prev_at, cur_at, start)
    return per_day


def _spread(per_day, kg, since, until, start):
    """Add ``kg`` used between ``since`` and ``until`` to ``per_day``, per local day, from ``start`` on."""
    span = (until - since).total_seconds()
    if span <= 0:
        per_day[timezone.localdate(until)] = per_day.get(timezone.localdate(until), 0.0) + kg
        return
    t = max(since, start)  # the share before the window is left out
    while t < until:
        local = timezone.localtime(t)
        next_midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        end = min(until, next_midnight)
        day = local.date()
        per_day[day] = per_day.get(day, 0.0) + kg * (end - t).total_seconds() / span
        t = end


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


# Admin readings / chart windows: "all" has no start.
RANGES = {'24h': timedelta(days=1), '7d': timedelta(days=7), '30d': timedelta(days=30), 'all': None}


def range_start(name, now=None):
    """Start of a named window (``RANGES``), or None for all of it."""
    span = RANGES.get(name, RANGES['7d'])
    return None if span is None else (now or timezone.now()) - span


def reading_row(device, reading):
    """One reading for the admin Readings table / CSV, with gas from the current profile."""
    weight = to_kg(reading.weight, reading.unit)
    level = gas_from_weight(device, weight)
    return {
        'id': reading.id,
        'received_at': reading.received_at.isoformat(),
        'weight_kg': round(weight, 3),
        'gas_kg': level[0] if level else None,
        'gas_pct': level[1] if level else None,
        'scale_error': level is None,
        'rssi_dbm': reading.rssi_dbm,
        'battery_voltage': float(reading.battery_voltage) if reading.battery_voltage is not None else None,
    }


def level_series(device, start, now=None, max_points=400):
    """
    The gas % over time for the level chart: ``[[iso time, pct or None], …]``,
    oldest first, from the current cylinder profile. A scale error is None (a
    gap in the line), and so is a time with no readings for longer than the
    site's offline window (``site_offline_after``): an outage is a break, never
    a slope drawn across it. Thinned to about ``max_points`` by keeping every
    n-th reading plus the latest (and every break), so steps and refills stay
    visible.
    """
    now = now or timezone.now()
    rows = list(
        device.readings.filter(received_at__gte=start, received_at__lte=now)
        .order_by('received_at')
        .values_list('weight', 'unit', 'received_at')
    )
    window = site_offline_after(device)
    step = max(1, -(-len(rows) // max_points))  # ceil
    out = []
    for i, (weight, unit, at) in enumerate(rows):
        if i and at - rows[i - 1][2] > window:
            gap_at = rows[i - 1][2] + (at - rows[i - 1][2]) / 2
            out.append([gap_at.isoformat(), None])
        if i % step and i != len(rows) - 1:
            continue
        level = gas_from_weight(device, to_kg(weight, unit))
        out.append([at.isoformat(), level[1] if level else None])
    return out


def usage_rate(device, now=None):
    """Average gas used a day over the last ``ESTIMATE_WINDOW_DAYS`` days, kg (None without use)."""
    used = sum(d['kg'] for d in daily_consumption(device, days=ESTIMATE_WINDOW_DAYS, now=now))
    return round(used / ESTIMATE_WINDOW_DAYS, 2) if used > 0 else None


# A rise of at least this share of a full cylinder between two readings is a refill.
REFILL_MIN_SHARE = 0.2


def refill_times(device, start, now=None):
    """
    When the cylinder was refilled (or swapped) since ``start``: the gas rose by
    at least ``REFILL_MIN_SHARE`` of a full cylinder between two readings the
    scale got right. Oldest first.
    """
    now = now or timezone.now()
    full = float(device.full_gas_kg)
    prev, out = None, []
    for weight, unit, at in (
        device.readings.filter(received_at__gte=start, received_at__lte=now)
        .order_by('received_at')
        .values_list('weight', 'unit', 'received_at')
    ):
        level = gas_from_weight(device, to_kg(weight, unit))
        if level is None:
            continue
        if prev is not None and level[0] - prev >= full * REFILL_MIN_SHARE:
            out.append(at)
        prev = level[0]
    return out


def week_usage(device, now=None):
    """Gas used since Monday (local time), kg."""
    now = now or timezone.now()
    monday = timezone.localdate(now) - timedelta(days=timezone.localdate(now).weekday())
    per_day = _use_per_day(device, now - timedelta(days=8), now)
    return round(sum(kg for day, kg in per_day.items() if day >= monday), 2)
