"""
Staff-only endpoints backing the Gas Guard admin panel (/gas-guard/admin).

These let the APS team register a scale, read back its API key to flash onto the
hardware, assign the site to a client, and check that readings are arriving —
without going through Django admin.

Every view here is gated on ``IsAdminUser`` against a *Gas Guard* staff user
(``gg_users.GasGuardUser.is_staff``). Gas Guard has its own user table and JWT
audience, entirely separate from the APS website's ``auth.User``, so an APS
admin is NOT an admin here and vice versa.

Note these serve ``AdminScaleDeviceSerializer``, which includes ``api_key`` —
that field must never leak into an owner-facing endpoint.
"""

import csv
import logging

from django.db.models import Count, Max, Min
from django.http import Http404, HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import status
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.gas_guard.users.authentication import GasGuardJWTAuthentication
from apps.gas_guard.users.models import GasGuardUser
from .models import ScaleDevice, generate_api_key
from .serializers import AdminScaleDeviceSerializer
from .services import (
    RANGES,
    estimate_days_left,
    has_gas_level,
    level_series,
    range_start,
    reading_row,
    recent_readings,
    report_interval,
    site_health,
    usage_rate,
)

logger = logging.getLogger(__name__)


def _site(pk):
    try:
        return ScaleDevice.objects.get(pk=pk)
    except ScaleDevice.DoesNotExist:
        raise Http404('Site not found.')


def _int_param(request, name, default, low, high):
    try:
        return min(max(int(request.query_params.get(name, default)), low), high)
    except ValueError:
        return default


def _readings_in_range(device, request):
    """The site's readings in ``?range=`` (24h / 7d / 30d / all, default 7d), newest first."""
    rng = request.query_params.get('range', '7d')
    start = range_start(rng if rng in RANGES else '7d')
    readings = device.readings.all()
    return readings if start is None else readings.filter(received_at__gte=start)


def _site_extras(device):
    """
    What the site page adds to the list's fields: usage over the last 7 days
    (``kg_per_day``), days left at that rate (only with a real gas level), and
    today's signal range.
    """
    now = timezone.now()
    recent = recent_readings(device)
    latest = recent[0] if recent else None
    health = site_health(device, latest, now, interval=report_interval(recent))
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    rssi = device.readings.filter(received_at__gte=today, rssi_dbm__isnull=False).aggregate(
        low=Min('rssi_dbm'), high=Max('rssi_dbm'),
    )
    return {
        'kg_per_day': usage_rate(device, now),
        'est_days_left': estimate_days_left(device, latest, now) if has_gas_level(health) else None,
        'rssi_today_min': rssi['low'],
        'rssi_today_max': rssi['high'],
    }


def _invalid(serializer):
    """400 whose ``detail`` names the first problem (the panel shows ``detail`` only)."""
    first = next(iter(serializer.errors.values()), ['Invalid input.'])
    detail = first[0] if isinstance(first, list) and first else 'Invalid input.'
    return Response({'detail': str(detail), 'errors': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)


class AdminSiteListView(APIView):
    """
    GET  — every registered site, with its API key, owner and reading stats.
    POST — register a new site; the response carries its generated API key.
    """

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        devices = (
            ScaleDevice.objects.select_related('owner')
            .prefetch_related('subscriptions')
            .annotate(_n=Count('readings'))
            .order_by('-created_at')
        )
        serializer = AdminScaleDeviceSerializer(devices, many=True)
        return Response(serializer.data)

    def post(self, request):
        serializer = AdminScaleDeviceSerializer(data=request.data)
        if not serializer.is_valid():
            return _invalid(serializer)
        device = serializer.save()
        logger.info(
            f'Site registered by {request.user.email}: '
            f'{device.name or device.device_id} (id={device.id})'
        )
        return Response(
            AdminScaleDeviceSerializer(device).data,
            status=status.HTTP_201_CREATED,
        )


class AdminSiteDetailView(APIView):
    """
    GET    — one site, with its API key and stats.
    PATCH  — edit its details, including reassigning ``owner`` to a client.
    DELETE — remove the site (and, by cascade, its readings and subscription).
    """

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def _get(self, pk):
        try:
            return ScaleDevice.objects.select_related('owner').get(pk=pk)
        except ScaleDevice.DoesNotExist:
            raise Http404('Site not found.')

    def get(self, request, pk):
        device = self._get(pk)
        return Response({**AdminScaleDeviceSerializer(device).data, **_site_extras(device)})

    def patch(self, request, pk):
        device = self._get(pk)
        serializer = AdminScaleDeviceSerializer(device, data=request.data, partial=True)
        if not serializer.is_valid():
            return _invalid(serializer)
        serializer.save()
        logger.info(f'Site {pk} updated by {request.user.email}')
        return Response(AdminScaleDeviceSerializer(device).data)

    def delete(self, request, pk):
        device = self._get(pk)
        label = device.name or device.device_id
        device.delete()
        logger.warning(f'Site {pk} ({label}) deleted by {request.user.email}')
        return Response(status=status.HTTP_204_NO_CONTENT)


class AdminSiteRegenerateKeyView(APIView):
    """
    POST — issue a fresh API key for a site.

    The previous key stops working immediately, so the device must be reflashed
    with the new one. Used when a key leaks or is lost.
    """

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request, pk):
        try:
            device = ScaleDevice.objects.get(pk=pk)
        except ScaleDevice.DoesNotExist:
            raise Http404('Site not found.')

        device.api_key = generate_api_key()
        device.save(update_fields=['api_key', 'updated_at'])
        logger.warning(
            f'API key regenerated for site {pk} by {request.user.email} — '
            f'the device must be reflashed.'
        )
        return Response(AdminScaleDeviceSerializer(device).data)


class AdminSiteReadingsView(APIView):
    """
    GET — one site's readings, newest first, a page at a time.

    ``?range=24h|7d|30d|all`` (default 7d), ``?page=<n>`` (from 1) and
    ``?page_size=<n>`` (default 25, max 200). Returns ``count`` (in the range),
    ``total`` (all time) and ``results``; each row carries the gas worked out
    with the site's current cylinder profile (null on a scale error).
    """

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        device = _site(pk)
        page = _int_param(request, 'page', 1, 1, 100_000)
        size = _int_param(request, 'page_size', 25, 1, 200)
        readings = _readings_in_range(device, request)
        count = readings.count()
        rows = readings[(page - 1) * size:page * size]  # model ordering: newest first
        return Response({
            'count': count,
            'total': device.readings.count(),
            'page': page,
            'page_size': size,
            'results': [reading_row(device, r) for r in rows],
        })


class AdminSiteReadingsExportView(APIView):
    """GET — one site's readings in ``?range=`` as a CSV download (newest first)."""

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        device = _site(pk)
        rng = request.query_params.get('range', '7d')
        if rng not in RANGES:
            rng = '7d'
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        slug = slugify(device.name or device.device_id or '') or f'site-{device.pk}'
        response['Content-Disposition'] = f'attachment; filename="{slug}-readings-{rng}.csv"'
        writer = csv.writer(response)
        writer.writerow([
            'Received (UTC)', 'Weight on scale (kg)', 'Gas left (kg)', 'Gas %',
            'Scale error', 'Signal (dBm)', 'Battery (V)',
        ])
        blank = lambda v: '' if v is None else v  # noqa: E731
        for reading in _readings_in_range(device, request).iterator(chunk_size=2000):
            row = reading_row(device, reading)
            writer.writerow([
                row['received_at'], row['weight_kg'], blank(row['gas_kg']), blank(row['gas_pct']),
                'yes' if row['scale_error'] else '', blank(row['rssi_dbm']), blank(row['battery_voltage']),
            ])
        logger.info(f'Readings of site {pk} ({rng}) exported by {request.user.email}')
        return response


class AdminSiteLevelsView(APIView):
    """GET — the gas level chart: ``?range=24h|7d|30d`` (default 7d) → ``{start, end, points}``."""

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        device = _site(pk)
        now = timezone.now()
        rng = request.query_params.get('range', '7d')
        start = range_start(rng if rng in ('24h', '7d', '30d') else '7d', now)
        return Response({
            'start': start.isoformat(),
            'end': now.isoformat(),
            'points': level_series(device, start, now),
        })


class AdminClientListView(APIView):
    """
    GET — Gas Guard accounts a site can be assigned to.

    Feeds the owner picker in the admin panel. Returns the fields needed to
    identify a person plus their site count, so staff can tell two similar
    accounts apart. ``?q=`` filters on email or name.
    """

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        clients = GasGuardUser.objects.filter(is_active=True)
        query = (request.query_params.get('q') or '').strip()
        if query:
            from django.db.models import Q

            clients = clients.filter(
                Q(email__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
            )
        clients = clients.annotate(site_count=Count('devices')).order_by('email')

        return Response([
            {
                'id': c.id,
                'email': c.email,
                'firstName': c.first_name,
                'lastName': c.last_name,
                'tier': c.tier,
                'isStaff': c.is_staff,
                'siteCount': c.site_count,
            }
            for c in clients
        ])


class AdminSiteSubscriptionsView(APIView):
    """
    GET — every site's billing state, keyed by device id.

    Billing is per-site, so this mirrors what the client sees on their Plans
    page and lets staff answer billing questions without the Django admin.
    """

    authentication_classes = [GasGuardJWTAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        from apps.gas_guard.subscription.models import Subscription, billing_status

        subs = Subscription.objects.filter(device__isnull=False).select_related(
            'device', 'user'
        )
        return Response({
            str(s.device_id): {
                'status': billing_status(s),
                'startedAt': s.created_at.isoformat(),
                'endsAt': s.ends_at.isoformat() if s.ends_at else None,
                'monitoringActive': s.is_active,
                'monitoringMonths': s.subscription_length,
                'lastPaymentDate': (
                    s.last_payment_date.isoformat() if s.last_payment_date else None
                ),
                'swapAddonActive': s.swap_addon_active,
                'swapAddonMonths': s.swap_addon_length,
                'swapAddonLastPaymentDate': (
                    s.swap_addon_last_payment_date.isoformat()
                    if s.swap_addon_last_payment_date else None
                ),
                'swapAddonEndsAt': s.swap_addon_ends_at.isoformat() if s.swap_addon_ends_at else None,
            }
            for s in subs
        })
