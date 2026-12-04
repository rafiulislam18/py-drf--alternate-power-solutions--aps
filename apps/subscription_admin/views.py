"""
Website subscriptions in the staff dashboard (Sales → Subscriptions), mounted
at ``/subscriptions/``. One list over the two plans:

- ``monitoring``  — Inverter & Battery Monitoring Plan (``apps.subscription``), with free call-outs
- ``maintenance`` — Solar & Inverter Maintenance Plan (``apps.request_solar_cleaning``)

``GET  staff/``  ?plan=monitoring|maintenance  &status=active,overdue,cancelled,unfinished
&attention=1  &q=<name, email, phone, address, inverter, comments or key>
&ordering=newest|oldest|last_payment|payment_age|months|callouts|name  &page=<n>
&archived=1 | &include_archived=1
→ 25 a page; ``counts`` per status (before the status filter); ``summary``
for the tiles (active / attention / overdue / cancelled over every
subscription in the current Active | Archived view, ignoring the filters,
each equal to its tile's list); ``archived_count``. Without a status filter
the list leaves out unfinished checkouts.

``GET   staff/<plan>/<id>/`` → everything, the payments, the client's dashboard
account (same verified email) with its tickets, and their other subscriptions.
``PATCH staff/<plan>/<id>/`` {staff_comments} (subscriptions.edit)
``POST  staff/<plan>/<id>/use-callout/`` {job: "APS-123" | ticket: "APS-1004", note}
       → call-out balance − 1, in the history with what it was used for (subscriptions.edit);
       the response's ``callout_use`` is what "Undo" sends back
``POST  staff/<plan>/<id>/callout-uses/<use>/undo/`` → that call-out back (+1), once (subscriptions.edit)

The call-out balance only ever changes by "Use a call-out" (−1), its Undo
(+1) and the automatic 2 at every 12 paid months: there's no way to set it.
``POST  staff/<plan>/<id>/archive/`` · ``…/unarchive/`` ·
``POST  staff/bulk-archive/`` {ids: ["monitoring-157", …], archived} (subscriptions.archive)

Statuses and "needs attention": ``rules``. Staff can't cancel a subscription:
only the customer can (client dashboard / Manage your subscriptions). Staff
edits never move ``updated_at`` (the sheet's "Last Update on Database").
"""

import re
from datetime import datetime, timezone as dt_timezone

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.client_portal.models import TICKET_NUMBER_OFFSET, Ticket
from apps.jobs.visibility import visible_jobs
from apps.records import archive, audit
from apps.records.models import display_name
from apps.request_solar_cleaning.models import Subscription as MaintenanceSubscription
from apps.staff.access import has_perm
from apps.staff.permissions import HasDashboardPerm
from apps.subscription.models import Subscription as MonitoringSubscription

from . import rules
from .models import CallOutUse

PAGE_SIZE = 25
MAX_COMMENTS = 5000
MAX_NOTE = 500

PLANS = {m.plan_key: m for m in (MonitoringSubscription, MaintenanceSubscription)}
KEY_RE = re.compile(r'^(monitoring|maintenance)-(\d{1,9})$')
# A key typed in the search: "monitoring:157", "monitoring-157", "#157" or "157".
SEARCH_KEY_RE = re.compile(r'^(?:(monitoring|maintenance)\s*[:\-]?\s*)?#?(\d{1,9})$', re.I)
NUMBER_RE = re.compile(r'^(?:APS\s*-?\s*)?(\d{1,7})$', re.I)
_EARLIEST = datetime.min.replace(tzinfo=dt_timezone.utc)

ORDERINGS = ('newest', 'oldest', 'last_payment', 'payment_age', 'months', 'callouts', 'name')


def _int(value, default=1):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _bad(field, message):
    body = {'detail': message} if field == 'detail' else {'detail': message, field: [message]}
    return Response(body, status=status.HTTP_400_BAD_REQUEST)


def row(sub, now=None):
    client = sub.client
    state = rules.status_of(sub, now)
    return {
        'key': f'{sub.plan_key}-{sub.pk}',
        'sheet_key': sub.key,
        'plan': sub.plan_key,
        'plan_label': sub.plan_label,
        'id': sub.pk,
        'client_name': (client.name if client else '') or '',
        'client_email': (client.email if client else '') or '',
        'client_phone': (client.phone if client else '') or '',
        'address': sub.address or '',
        'inverter_type': sub.inverter_type or '',
        'inverter_size': getattr(sub, 'inverter_size', '') or '',
        'installed_panels': getattr(sub, 'installed_panels_count', '') or '',
        'months': sub.subscription_length,
        'has_callouts': sub.has_callouts,
        'call_out_balance': rules.callouts(sub),
        'last_payment_date': sub.last_payment_date,
        'created_at': sub.created_at,
        'updated_at': sub.updated_at,
        'is_active': sub.is_active,
        'status': state,
        'status_label': rules.STATUS_LABELS[state],
        'attention': rules.needs_attention(sub),
        'critical': rules.is_critical(sub),
        'staff_comments': sub.staff_comments,
        **archive.archive_data(sub),
    }


def _search(model, q):
    """The search filter for one plan, or None when the query names the other plan."""
    key = SEARCH_KEY_RE.match(q)
    if key and key.group(1) and key.group(1).lower() != model.plan_key:
        return None
    match = (Q(client__name__icontains=q) | Q(client__email__icontains=q) | Q(client__phone__icontains=q)
             | Q(address__icontains=q) | Q(inverter_type__icontains=q) | Q(staff_comments__icontains=q))
    if key:
        match |= Q(pk=int(key.group(2)))
    return match


def _sort(rows, ordering):
    def paid_ref(r):
        return r['last_payment_date'] or r['created_at']

    if ordering == 'oldest':
        rows.sort(key=lambda r: (r['created_at'], r['id']))
    elif ordering == 'last_payment':  # most recent payment first, never paid last
        rows.sort(key=lambda r: (r['last_payment_date'] or _EARLIEST, r['created_at']), reverse=True)
    elif ordering == 'payment_age':  # longest without a payment first
        rows.sort(key=lambda r: (paid_ref(r), r['created_at']))
    elif ordering == 'months':
        rows.sort(key=lambda r: (r['months'], r['created_at']), reverse=True)
    elif ordering == 'callouts':  # most call-outs owed first, plans without call-outs last
        rows.sort(key=lambda r: (r['call_out_balance'] if r['call_out_balance'] is not None else -1,
                                 r['created_at']), reverse=True)
    elif ordering == 'name':
        rows.sort(key=lambda r: (r['client_name'].lower(), r['created_at']))
    else:  # newest
        rows.sort(key=lambda r: (r['created_at'], r['id']), reverse=True)


def subscriptions_summary(archived=False, now=None):
    """The tiles: counts over every subscription in the Active or Archived view."""
    totals = {'active': 0, 'attention': 0, 'overdue': 0, 'cancelled': 0}
    for model in PLANS.values():
        qs = rules.with_paid_ref(model.objects.filter(archived_at__isnull=not archived))
        counts = qs.aggregate(
            active=Count('pk', filter=rules.status_q('active', now)),
            overdue=Count('pk', filter=rules.status_q('overdue', now)),
            cancelled=Count('pk', filter=rules.status_q('cancelled', now)),
        )
        attention = rules.attention_q(model)
        counts['attention'] = qs.filter(attention).count() if attention is not None else 0
        for name, n in counts.items():
            totals[name] += n
    return totals


class StaffSubscriptionListView(APIView):
    permission_classes = [HasDashboardPerm]
    dashboard_perms = {'GET': 'subscriptions.view'}

    def get(self, request):
        p = request.query_params
        now = timezone.now()
        q = ' '.join((p.get('q') or '').split())[:100]
        plan = p.get('plan') if p.get('plan') in PLANS else ''
        statuses = [s for s in (p.get('status') or '').split(',') if s in rules.STATUSES]
        ordering = p.get('ordering') if p.get('ordering') in ORDERINGS else 'newest'

        querysets = []
        for model in ([PLANS[plan]] if plan else PLANS.values()):
            qs = archive.filter_archived(rules.with_paid_ref(model.objects.select_related('client', 'archived_by')), p)
            if q:
                match = _search(model, q)
                if match is None:
                    continue
                qs = qs.filter(match)
            if p.get('attention'):
                attention = rules.attention_q(model)
                if attention is None:
                    continue
                qs = qs.filter(attention)
            querysets.append(qs)

        counts = {s: sum(qs.filter(rules.status_q(s, now)).count() for qs in querysets) for s in rules.STATUSES}
        counts['all'] = sum(n for s, n in counts.items() if s != 'unfinished')

        wanted = Q()
        for s in statuses or [s for s in rules.STATUSES if s != 'unfinished']:
            wanted |= rules.status_q(s, now)
        rows = [row(sub, now) for qs in querysets for sub in qs.filter(wanted)]
        _sort(rows, ordering)

        total = len(rows)
        pages = max(1, -(-total // PAGE_SIZE))
        page = min(_int(p.get('page')), pages)
        start = (page - 1) * PAGE_SIZE
        return Response({
            'results': rows[start:start + PAGE_SIZE],
            'count': total,
            'page': page,
            'total_pages': pages,
            'counts': counts,
            'summary': subscriptions_summary(archive.archive_view(p) == 'archived', now),
            'archived_count': sum(archive.archived_count(m.objects.all()) for m in PLANS.values()),
            'overdue_days': rules.OVERDUE_DAYS,
            'critical_callouts': rules.CRITICAL_CALLOUTS,
        })


def _find(plan, pk, lock=False):
    model = PLANS.get(plan)
    if model is None:
        raise Http404
    qs = model.objects.select_related('client', 'archived_by')
    if lock:
        qs = qs.select_for_update(of=('self',))
    obj = qs.filter(pk=pk).first()
    if obj is None:
        raise Http404
    return obj


def _money(value):
    return str(value) if value is not None else None


def _payments(sub):
    out = []
    for pay in sub.payments.order_by('-created_at', '-id'):
        payload = pay.raw_payload or {}
        out.append({
            'id': pay.pk,
            'date': pay.created_at,
            'amount_gross': _money(pay.amount_gross),
            'amount_fee': _money(pay.amount_fee),
            'amount_net': _money(pay.amount_net),
            'status': pay.payment_status,
            'item_name': pay.item_name,
            'pf_payment_id': pay.pf_payment_id,
            'source': 'manual' if payload.get('manual_entry') or not payload else 'payfast',
        })
    return out


def client_account(sub):
    """The client's dashboard account: a client login whose VERIFIED email is the
    subscription's email (the same match the client dashboard uses)."""
    email = ((sub.client.email if sub.client else '') or '').strip()
    if not email:
        return None
    return (User.objects.filter(email__iexact=email, client_profile__role='client',
                                client_profile__verified_email__iexact=email)
            .select_related('client_profile').order_by('pk').first())


def _account_data(user):
    if user is None:
        return None
    profile = user.client_profile
    return {'id': user.pk, 'username': user.username, 'email': user.email,
            'name': profile.company_name or user.get_full_name() or user.username, 'is_active': user.is_active}


def _tickets(account):
    return [{
        'id': t.pk,
        'reference': t.reference,
        'title': t.title,
        'status': t.status,
        'status_label': t.get_status_display(),
        'created_at': t.created_at,
        'archived_at': t.archived_at,
    } for t in Ticket.objects.filter(client=account).order_by('-created_at', '-id')[:20]]


def _others(sub, now):
    """Their other subscriptions (same email, either plan): re-signups and duplicates."""
    email = ((sub.client.email if sub.client else '') or '').strip()
    if not email:
        return []
    out = []
    for model in PLANS.values():
        qs = model.objects.filter(client__email__iexact=email).select_related('client')
        if model is type(sub):
            qs = qs.exclude(pk=sub.pk)
        for other in qs:
            state = rules.status_of(other, now)
            out.append({'key': f'{other.plan_key}-{other.pk}', 'sheet_key': other.key, 'plan': other.plan_key,
                        'plan_label': other.plan_label, 'id': other.pk, 'address': other.address or '',
                        'status': state, 'status_label': rules.STATUS_LABELS[state],
                        'months': other.subscription_length, 'last_payment_date': other.last_payment_date,
                        'created_at': other.created_at, 'archived_at': other.archived_at})
    out.sort(key=lambda o: o['created_at'], reverse=True)
    return out


def _callout_uses(sub):
    """Every call-out used (newest first), with whether it can still be undone."""
    if not sub.has_callouts:
        return []
    out = []
    uses = CallOutUse.objects.filter(plan=sub.plan_key, subscription_id=sub.pk).select_related('used_by', 'undone_by')
    for use in uses:
        blocked = use.undo_blocked_reason(sub)
        out.append({
            'id': use.pk,
            # The "Call-out used" entry in the History tab, which gets the Undo button.
            'audit_entry_id': use.audit_entry_id,
            'used_for': use.used_for,
            'note': use.note,
            'used_at': use.used_at,
            'used_by': display_name(use.used_by) if use.used_by else '',
            'undone_at': use.undone_at,
            'undone_by': display_name(use.undone_by) if use.undone_by else '',
            'can_undo': not blocked,
            'undo_blocked': '' if use.undone_at else blocked,
        })
    return out


def detail(sub, user):
    now = timezone.now()
    account = client_account(sub)
    sees_tickets = has_perm(user, 'tickets.view')
    return {
        **row(sub, now),
        'payfast_payment_id': sub.payfast_payment_id or '',
        'has_payfast_token': bool(sub.payfast_token),
        'payments': _payments(sub),
        'account': _account_data(account),
        # None = not allowed to see tickets (no tickets.view); [] = none.
        'tickets': (_tickets(account) if account else []) if sees_tickets else None,
        'other_subscriptions': _others(sub, now),
        'callout_uses': _callout_uses(sub),
        # For the History tab: GET /records/history/<history_type>/<id>/
        'history_type': type(sub)._meta.label_lower,
    }


class StaffSubscriptionDetailView(APIView):
    permission_classes = [HasDashboardPerm]
    dashboard_perms = {'GET': 'subscriptions.view', 'PATCH': 'subscriptions.edit'}

    def get(self, request, plan, pk):
        return Response(detail(_find(plan, pk), request.user))

    @transaction.atomic
    def patch(self, request, plan, pk):
        sub = _find(plan, pk, lock=True)
        data = request.data if isinstance(request.data, dict) else {}
        before = audit.snapshot(sub)
        fields = []
        if 'staff_comments' in data:
            comments = data['staff_comments']
            if comments is None:
                comments = ''
            if not isinstance(comments, str):
                return _bad('staff_comments', 'Comments must be text.')
            comments = comments.strip()
            if len(comments) > MAX_COMMENTS:
                return _bad('staff_comments', f'Keep the comments under {MAX_COMMENTS} characters.')
            sub.staff_comments = comments
            fields.append('staff_comments')
        if 'call_out_balance' in data:
            return _bad('call_out_balance', 'The call-out balance can’t be set by hand: it only changes with '
                                            '“Use a call-out” (and its Undo) and every 12 paid months.')
        if not fields:
            return _bad('detail', 'Nothing to change: send staff_comments.')

        sub.save(update_fields=fields)  # never updated_at: that's when PayFast last changed it
        audit.log_update(request.user, sub, before)
        return Response(detail(sub, request.user))


def _number(value):
    match = NUMBER_RE.match(str(value).strip()) if isinstance(value, (str, int)) and not isinstance(value, bool) else None
    return int(match.group(1)) if match else None


class UseCalloutView(APIView):
    """One free call-out used: the balance goes down by 1, and the history says
    which job or ticket it was used for (and the optional note)."""

    permission_classes = [HasDashboardPerm]
    dashboard_perms = {'POST': 'subscriptions.edit'}

    @transaction.atomic
    def post(self, request, plan, pk):
        sub = _find(plan, pk, lock=True)
        if not sub.has_callouts:
            return _bad('detail', f'The {sub.plan_label} has no call-outs.')
        if sub.call_out_balance < 1:
            return _bad('detail', 'There are no free call-outs left to use.')
        data = request.data if isinstance(request.data, dict) else {}
        job_ref, ticket_ref = data.get('job'), data.get('ticket')
        has_job = job_ref not in (None, '')
        has_ticket = ticket_ref not in (None, '')
        if has_job == has_ticket:
            return _bad('job', 'Choose the job or the ticket the call-out was used for.')
        note = data.get('note') or ''
        if not isinstance(note, str) or len(note.strip()) > MAX_NOTE:
            return _bad('note', f'Keep the note under {MAX_NOTE} characters.')

        if has_job:
            number = _number(job_ref)
            job = visible_jobs(request.user).filter(number=number).first() if number else None
            if job is None:
                return _bad('job', 'No job with that number (e.g. APS-123).')
            used_for = f'{job.job_id} — {job.client_name}' if job.client_name else job.job_id
        else:
            number = _number(ticket_ref)
            ticket = Ticket.objects.filter(pk=number - TICKET_NUMBER_OFFSET).first() \
                if number and number > TICKET_NUMBER_OFFSET else None
            if ticket is None:
                return _bad('ticket', 'No ticket with that number (e.g. APS-1004).')
            used_for = str(ticket)

        old = sub.call_out_balance
        sub.call_out_balance = old - 1
        sub.save(update_fields=['call_out_balance'])
        entry = audit.log(request.user, 'callout_used', sub, changes={
            'call_out_balance': audit.change('Call-out balance', str(old), str(sub.call_out_balance)),
            'used_for': audit.change('Used for', '', used_for[:200]),
        }, summary=note.strip())
        use = CallOutUse.objects.create(plan=sub.plan_key, subscription_id=sub.pk, audit_entry_id=entry.pk,
                                        used_for=used_for[:200], note=note.strip(),
                                        months_at_use=sub.subscription_length, used_by=request.user)
        return Response({**detail(sub, request.user), 'callout_use': {'id': use.pk, 'used_for': use.used_for}})


class UndoCalloutView(APIView):
    """A call-out used by mistake: add it back (+1), once, with its own history
    entry. Not after the balance was renewed by a later 12-month payment."""

    permission_classes = [HasDashboardPerm]
    dashboard_perms = {'POST': 'subscriptions.edit'}

    @transaction.atomic
    def post(self, request, plan, pk, use_id):
        sub = _find(plan, pk, lock=True)
        use = CallOutUse.objects.select_for_update().filter(pk=use_id, plan=sub.plan_key,
                                                            subscription_id=sub.pk).first()
        if use is None:
            raise Http404
        reason = use.undo_blocked_reason(sub)
        if reason:
            return _bad('detail', reason)
        old = sub.call_out_balance
        sub.call_out_balance = old + 1
        sub.save(update_fields=['call_out_balance'])
        use.undone_at = timezone.now()
        use.undone_by = request.user
        use.save(update_fields=['undone_at', 'undone_by'])
        used_on = timezone.localtime(use.used_at).strftime('%d/%m/%Y')
        audit.log(request.user, 'callout_undone', sub, changes={
            'call_out_balance': audit.change('Call-out balance', str(old), str(sub.call_out_balance)),
            'used_for': audit.change('Undone: used for', use.used_for, ''),
        }, summary=f'Used on {used_on} by mistake: the call-out is back')
        return Response(detail(sub, request.user))


class StaffSubscriptionArchiveView(archive.ArchiveView):
    section = 'subscriptions'

    def get_item(self, plan, pk):
        return _find(plan, pk, lock=True)

    def item_data(self, obj):
        return {'key': f'{obj.plan_key}-{obj.pk}', 'plan': obj.plan_key, 'id': obj.pk,
                **archive.archive_data(obj)}


class StaffSubscriptionUnarchiveView(StaffSubscriptionArchiveView):
    archived = False


class StaffSubscriptionBulkArchiveView(archive.BulkArchiveView):
    """ids are the list's keys: "monitoring-157", "maintenance-29"."""

    section = 'subscriptions'

    def clean_id(self, value):
        return value if isinstance(value, str) and KEY_RE.match(value) else None

    def find(self, keys):
        found = {}
        for key in keys:
            plan, pk = KEY_RE.match(key).groups()
            obj = PLANS[plan].objects.select_for_update().filter(pk=int(pk)).first()
            if obj is not None:
                found[key] = obj
        return found
