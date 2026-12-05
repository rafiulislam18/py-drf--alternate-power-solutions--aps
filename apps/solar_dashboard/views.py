import uuid as uuid_lib
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User, update_last_login
from django.db.models import Q, Min, Max
from rest_framework.views import APIView
from rest_framework import status
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.core.models import ClientProfile
from apps.core.roles import get_role
from apps.records import audit
from apps.records.models import AuditLog
from apps.staff.access import denied_message, has_perm, permissions_for, role_of
from .models import SolarReport, SiteData, Site
from apps.accounts.appearance import get_appearance
from apps.accounts.authentication import DashboardTokenRefreshSerializer
from apps.accounts.login import resolve_login_identifier
from apps.accounts.tokens import password_version
from apps.accounts.views import queue_verification
from .throttling import LoginIpThrottle, LoginUsernameThrottle
from .serializers import (
    SolarReportSerializer,
    SolarReportListSerializer,
    ClientUserSerializer,
    CreateClientUserSerializer,
    PublicClientSerializer,
    SiteSerializer,
)


# The numeric metrics summed per site across a date range. (The old hardcoded
# client name + site-name list are gone — the aggregate view now works for any
# client using their real Site records.)
AGGREGATE_NUMERIC_FIELDS = [
    'solar_yield', 'battery_charge', 'usable_solar',
    'estimated_saving', 'used_from_battery',
    'sell_to_grid_kwh', 'sell_to_grid_r',
    'grid_consumption', 'total_consumption',
]


class DashboardTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Sign in with username or email + password (see apps.accounts)."""

    default_error_messages = {
        'no_active_account': 'No active account found with that username or email and password.',
    }

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        # Changing the password changes this, which ends every other session.
        token['pv'] = password_version(user)
        return token

    def validate(self, attrs):
        attrs[self.username_field] = resolve_login_identifier(attrs.get(self.username_field))
        data = super().validate(attrs)
        user = self.user
        try:
            profile = user.client_profile
        except ClientProfile.DoesNotExist:
            profile = None

        # A self-registered account can't be used until its email is confirmed
        # (only reached with the right password, so it reveals nothing new).
        if profile and profile.self_registered and not profile.email_verified:
            queue_verification(user)
            raise PermissionDenied(
                f"Please confirm your email first. We've sent a link to {user.email}. "
                f"Click it, then sign in."
            )

        update_last_login(None, user)  # "last signed in" on the Staff accounts page
        audit.log(user, 'signed_in', audit.account(user), section='')
        data['role'] = get_role(user)
        # What this staff member may do on the dashboard (superusers and Admins: everything).
        data['is_superuser'] = bool(user.is_superuser and data['role'] == 'admin')
        data['staff_role'] = role_of(user)   # 'admin' / 'staff'; None for superusers and clients
        data['permissions'] = permissions_for(user)
        data['user_id'] = user.id
        data['username'] = user.username
        data['email'] = user.email
        data['company_name'] = profile.company_name if profile else ''
        data['image'] = profile.image.url if profile and profile.image else None
        # So the dashboard shows the account's theme straight after sign-in.
        data['appearance'] = get_appearance(user)
        return data


class DashboardTokenObtainPairView(TokenObtainPairView):
    serializer_class = DashboardTokenObtainPairSerializer
    throttle_classes = [LoginIpThrottle, LoginUsernameThrottle]


class DashboardTokenRefreshView(TokenRefreshView):
    serializer_class = DashboardTokenRefreshSerializer


def _forbid(request, *codes, any_of=False):
    """None when the signed-in staff member holds the permission(s) (all of
    them, or one with ``any_of``); otherwise the 403 to return."""
    if get_role(request.user) != 'admin':
        return Response({'error': 'Forbidden', 'detail': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)
    held = [code for code in codes if has_perm(request.user, code)]
    if (bool(held) if any_of else len(held) == len(codes)):
        return None
    message = denied_message(next(code for code in codes if code not in held))
    return Response({'error': message, 'detail': message}, status=status.HTTP_403_FORBIDDEN)


class ReportPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 50


class SolarReportListCreateView(APIView):
    pagination_class = ReportPagination

    def get_permissions(self):
        return [IsAuthenticated()]

    def get(self, request):
        search = request.query_params.get('search', '').strip()
        sort = request.query_params.get('sort', '-period_start')

        # Reports are listed by the period they cover (newest first by default).
        # The old created_at keys are kept as aliases for saved links.
        allowed_sorts = {
            '-period_start': '-period_start',
            'period_start': 'period_start',
            '-created_at': '-period_start',
            'created_at': 'period_start',
            'client_name': 'client__client_profile__company_name',
            '-client_name': '-client__client_profile__company_name',
        }
        order_by = allowed_sorts.get(sort, '-period_start')

        # Tie-breakers so paging is stable (many reports share a client, and
        # Postgres may otherwise return ties in any order); within a client,
        # newest period first.
        qs = SolarReport.objects.select_related('client__client_profile').order_by(
            order_by, '-period_start', '-pk')

        role = get_role(request.user)
        if role == 'client':
            qs = qs.filter(client=request.user)
        elif (denied := _forbid(request, 'reports.view')):
            return denied

        if search:
            qs = qs.filter(
                Q(client__client_profile__company_name__icontains=search) |
                Q(client__username__icontains=search)
            )

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(qs, request)
        serializer = SolarReportListSerializer(page, many=True, context={'request': request})
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        if (denied := _forbid(request, 'reports.create')):
            return denied
        serializer = SolarReportSerializer(data=request.data)
        if serializer.is_valid():
            report = serializer.save()
            audit.log_create(request.user, report)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class SolarReportDetailView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_object(self, uuid):
        try:
            return SolarReport.objects.prefetch_related('sites').select_related('client__client_profile').get(uuid=uuid)
        except SolarReport.DoesNotExist:
            return None

    def get(self, request, uuid):
        report = self.get_object(uuid)
        if report is None:
            return Response({'error': 'Report not found'}, status=status.HTTP_404_NOT_FOUND)
        serializer = SolarReportSerializer(report, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    def put(self, request, uuid):
        report = self.get_object(uuid)
        if report is None:
            return Response({'error': 'Report not found'}, status=status.HTTP_404_NOT_FOUND)
        if (denied := _forbid(request, 'reports.edit')):
            return denied
        serializer = SolarReportSerializer(report, data=request.data)
        if serializer.is_valid():
            before, figures = audit.snapshot(report), _site_figures(report)
            report = serializer.save()
            changed = _site_figures(report) != figures
            audit.log_update(request.user, report, before, summary='Site figures changed' if changed else '')
            return Response(serializer.data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, uuid):
        report = self.get_object(uuid)
        if report is None:
            return Response({'error': 'Report not found'}, status=status.HTTP_404_NOT_FOUND)
        if (denied := _forbid(request, 'reports.delete')):
            return denied
        report.trash(request.user)  # restorable from the Trash for TRASH_RETENTION_DAYS
        return Response(status=status.HTTP_204_NO_CONTENT)


def _site_figures(report):
    """The report's site rows as plain values, to tell whether an edit changed them."""
    return [tuple(row) for row in report.sites.order_by('order', 'pk').values_list(
        'site_id', 'solar_yield', 'battery_charge', 'usable_solar', 'estimated_saving',
        'used_from_battery', 'sell_to_grid_kwh', 'sell_to_grid_r', 'grid_consumption', 'total_consumption')]


class ClientListView(APIView):
    """Returns all client users (those with a ClientProfile role=client) for the dropdown."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Also the client picker of the report form, the reports list filter, the
        # tickets inbox's client filter and a staff-raised ticket.
        if (denied := _forbid(request, 'clients.view', 'reports.view', 'reports.create', 'reports.edit',
                              'tickets.view', 'tickets.create', any_of=True)):
            return denied
        clients = User.objects.filter(
            client_profile__role='client'
        ).select_related('client_profile').order_by('client_profile__company_name', 'username')
        serializer = ClientUserSerializer(clients, many=True, context={'request': request})
        return Response(serializer.data)


class CreateClientView(APIView):
    """Admin creates a new client account."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if (denied := _forbid(request, 'clients.create')):
            return denied
        serializer = CreateClientUserSerializer(data=request.data)
        if serializer.is_valid():
            user = serializer.save()
            audit.log(request.user, AuditLog.CREATED, audit.account(user), section='clients',
                      summary='New client account')
            if user.email:
                # Their email only works for sign-in once they click this link.
                queue_verification(user)
            return Response(
                ClientUserSerializer(user, context={'request': request}).data,
                status=status.HTTP_201_CREATED,
            )
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class SiteListCreateView(APIView):
    """Admin-only: list a client's sites, or create one.

    GET  /dashboard/sites/?client_id=<id>[&include_inactive=1]
    POST /dashboard/sites/   {client_id, name, has_battery}
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Also the site list of the report form and of a staff-raised ticket.
        if (denied := _forbid(request, 'clients.view', 'reports.view', 'reports.create', 'reports.edit',
                              'tickets.create', any_of=True)):
            return denied

        qs = Site.objects.select_related('client__client_profile')
        client_id = request.query_params.get('client_id')
        if client_id:
            qs = qs.filter(client_id=client_id)
        if request.query_params.get('include_inactive') not in ('1', 'true', 'yes'):
            qs = qs.filter(is_active=True)
        qs = qs.order_by('order', 'name')

        serializer = SiteSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data)

    def post(self, request):
        if (denied := _forbid(request, 'clients.edit')):
            return denied
        serializer = SiteSerializer(data=request.data, context={'request': request})
        if serializer.is_valid():
            audit.log_create(request.user, serializer.save())
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class SiteDetailView(APIView):
    """Admin-only: edit or retire a single site.

    PATCH  /dashboard/sites/<pk>/   (partial update; e.g. rename, toggle is_active)
    DELETE /dashboard/sites/<pk>/   (soft-retire by default; hard-delete blocked if
                                     the site has report history)
    """
    permission_classes = [IsAuthenticated]

    def get_object(self, pk):
        try:
            return Site.objects.select_related('client__client_profile').get(pk=pk)
        except Site.DoesNotExist:
            return None

    def patch(self, request, pk):
        if (denied := _forbid(request, 'clients.edit')):
            return denied
        site = self.get_object(pk)
        if site is None:
            return Response({'error': 'Site not found'}, status=status.HTTP_404_NOT_FOUND)
        serializer = SiteSerializer(site, data=request.data, partial=True,
                                    context={'request': request})
        if serializer.is_valid():
            before = audit.snapshot(site)
            audit.log_update(request.user, serializer.save(), before)
            return Response(serializer.data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, pk):
        if (denied := _forbid(request, 'clients.delete')):
            return denied
        site = self.get_object(pk)
        if site is None:
            return Response({'error': 'Site not found'}, status=status.HTTP_404_NOT_FOUND)

        # Protect report history: if any SiteData references this site, refuse a hard
        # delete and retire it instead (soft-delete).
        if site.data_rows.exists():
            site.is_active = False
            site.save(update_fields=['is_active', 'updated_at'])
            audit.log(request.user, AuditLog.UPDATED, site,
                      changes={'is_active': audit.change('Active', 'Yes', 'No')},
                      summary='Retired instead of deleted (it has report history)')
            return Response(
                {'detail': 'Site has report history; it was retired (is_active=False) '
                           'instead of deleted.',
                 'retired': True},
                status=status.HTTP_200_OK,
            )

        audit.log_remove(request.user, site)
        site.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _parse_date(value):
    try:
        y, m, d = value.split('-')
        return date(int(y), int(m), int(d))
    except Exception:
        return None


class SolarReportAggregateView(APIView):
    """Aggregate per-site values across reports overlapping [from, to] with
    pro-rata clipping plus daily-average extrapolation for uncovered days.

    Public (matches detail GET) so shared dashboard links keep working.

    Works for ANY client: the site list comes from that client's real Site records
    (active sites, UNION any site — active or retired — that has data within the
    selected range). Sites are matched by site_id, so renaming a site never splits
    its history. An active site with no data in the range shows as an all-zero row;
    a retired site with no data in the range is omitted.

    The aggregation math (pro-rata clipping + extrapolation) is unchanged.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        report_uuid = request.query_params.get('report_uuid')
        from_str = request.query_params.get('from')
        to_str = request.query_params.get('to')

        if not (report_uuid and from_str and to_str):
            return Response(
                {'error': 'report_uuid, from, and to are required'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            anchor = SolarReport.objects.select_related('client__client_profile').get(
                uuid=uuid_lib.UUID(str(report_uuid)))
        except (ValueError, SolarReport.DoesNotExist):
            return Response({'error': 'Report not found'}, status=status.HTTP_404_NOT_FOUND)

        client = anchor.client
        if client is None:
            return Response({'error': 'Aggregation requires a client-linked report'},
                            status=status.HTTP_400_BAD_REQUEST)

        from_d = _parse_date(from_str)
        to_d = _parse_date(to_str)
        if not from_d or not to_d or from_d > to_d:
            return Response({'error': 'Invalid date range'}, status=status.HTTP_400_BAD_REQUEST)

        bounds = SolarReport.objects.filter(client=client).aggregate(
            min_start=Min('period_start'),
            max_end=Max('period_end'),
        )
        min_start = bounds['min_start']
        max_end = bounds['max_end']
        if not min_start or not max_end:
            return Response({'error': 'No data for client'}, status=status.HTTP_404_NOT_FOUND)

        if from_d < min_start:
            from_d = min_start
        if to_d > max_end:
            to_d = max_end
        if from_d > to_d:
            return Response({'error': 'Range outside available data'}, status=status.HTTP_400_BAD_REQUEST)

        reports = (
            SolarReport.objects
            .filter(client=client, period_start__lte=to_d, period_end__gte=from_d)
            .prefetch_related('sites__site')
        )

        # Accumulate totals keyed by site_id (rename-safe). We also remember each
        # site's Site record so we can output name/battery/order and decide which
        # sites appear.
        per_site_totals = {}       # site_id -> {field: Decimal}
        sites_with_data = {}       # site_id -> Site instance (seen in range)

        # Clip each report to the range, and count how many reports cover each
        # day. Overlapping periods are refused on save, but older data may still
        # overlap: a day covered by N reports contributes 1/N from each, so it's
        # never counted twice.
        clipped = []
        cover = Counter()
        for report in reports:
            r_start = max(report.period_start, from_d)
            r_end = min(report.period_end, to_d)
            report_days = (report.period_end - report.period_start).days + 1
            if r_start > r_end or report_days <= 0:
                continue
            days = [r_start + timedelta(days=i) for i in range((r_end - r_start).days + 1)]
            clipped.append((report, days, report_days))
            cover.update(days)
        covered_days = set(cover)

        for report, days, report_days in clipped:
            share = sum(Decimal(1) / Decimal(cover[d]) for d in days)
            fraction = share / Decimal(report_days)

            for row in report.sites.all():
                site = row.site
                if site is None:
                    continue  # legacy row not linked to a Site; skip defensively
                sid = site.id
                sites_with_data[sid] = site
                totals = per_site_totals.setdefault(
                    sid, {f: Decimal('0') for f in AGGREGATE_NUMERIC_FIELDS})
                for field in AGGREGATE_NUMERIC_FIELDS:
                    val = getattr(row, field) or Decimal('0')
                    totals[field] += val * fraction

        # The display set: all currently-active sites, plus any site (active or
        # retired) that had data within the range.
        display_sites = {s.id: s for s in Site.objects.filter(client=client, is_active=True)}
        display_sites.update(sites_with_data)  # retired-but-has-data get included

        ordered_sites = sorted(
            display_sites.values(),
            key=lambda s: (s.order, s.name),
        )

        total_range_days = (to_d - from_d).days + 1
        covered_count = len(covered_days)
        uncovered_count = total_range_days - covered_count

        empty = {f: Decimal('0') for f in AGGREGATE_NUMERIC_FIELDS}
        sites_out = []
        for order_idx, site in enumerate(ordered_sites):
            totals = per_site_totals.get(site.id, empty)
            site_obj = {
                'id': site.id,
                'order': order_idx,
                'site_name': site.name,
                'has_battery': site.has_battery,
            }
            for field in AGGREGATE_NUMERIC_FIELDS:
                covered_total = totals[field]
                if covered_count > 0 and uncovered_count > 0:
                    daily_avg = covered_total / Decimal(covered_count)
                    final = covered_total + daily_avg * Decimal(uncovered_count)
                else:
                    final = covered_total
                site_obj[field] = str(final.quantize(Decimal('0.01')))
            sites_out.append(site_obj)

        client_data = PublicClientSerializer(client, context={'request': request}).data
        sibling_reports = list(
            SolarReport.objects
            .filter(client=client)
            .order_by('-period_start')
            .values('uuid', 'period_start', 'period_end')
        )
        sibling_reports = [
            {'uuid': str(r['uuid']), 'period_start': r['period_start'], 'period_end': r['period_end']}
            for r in sibling_reports
        ]

        return Response({
            'uuid': str(anchor.uuid),
            'client': client_data,
            'report_date': anchor.report_date,
            'period_start': from_d,
            'period_end': to_d,
            'created_at': anchor.created_at,
            'sites': sites_out,
            'sibling_reports': sibling_reports,
            'is_estimate': True,
            'covered_days': covered_count,
            'uncovered_days': uncovered_count,
        })


class SolarReportDateRangeView(APIView):
    """Returns the min period_start and max period_end across the client's
    reports — used by the frontend to clamp date pickers.

    Public to support shared dashboard links.
    """
    permission_classes = [AllowAny]

    def get(self, request, uuid):
        try:
            anchor = SolarReport.objects.select_related('client__client_profile').get(uuid=uuid)
        except SolarReport.DoesNotExist:
            return Response({'error': 'Report not found'}, status=status.HTTP_404_NOT_FOUND)

        if anchor.client is None:
            return Response({'error': 'Report has no client'}, status=status.HTTP_400_BAD_REQUEST)

        bounds = SolarReport.objects.filter(client=anchor.client).aggregate(
            min_start=Min('period_start'),
            max_end=Max('period_end'),
        )
        if not bounds['min_start']:
            return Response({'error': 'No data'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'min_date': bounds['min_start'],
            'max_date': bounds['max_end'],
        })
