"""
The subscription statuses and "needs attention", in one place.

Subscriptions have no status field: PayFast tells us about payments and
cancellations, so the status is worked out from ``is_active``, the PayFast
token and the last payment. Every subscription has exactly one:

- ``active``      paying: active, last payment within ``OVERDUE_DAYS``
- ``overdue``     still active, but no payment for ``OVERDUE_DAYS`` or more
                  (a failed card: PayFast only tells us when it cancels)
- ``cancelled``   inactive after being paid at least once
- ``unfinished``  checkout never finished (never paid, never active)

A subscription without a payment date yet counts from the day it was created.

Needs attention = active (incl. overdue) with free call-outs still owed
(``call_out_balance`` 1+); ``CRITICAL_CALLOUTS`` or more is critical. Only the
monitoring plan has call-outs.
"""

from datetime import timedelta

from django.db.models import F, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

OVERDUE_DAYS = 35
CRITICAL_CALLOUTS = 3

STATUSES = ('active', 'overdue', 'cancelled', 'unfinished')
STATUS_LABELS = {
    'active': 'Active',
    'overdue': 'Payment overdue',
    'cancelled': 'Cancelled',
    'unfinished': 'Checkout not finished',
}

PAID = Q(payfast_token__gt='') | Q(last_payment_date__isnull=False)


def overdue_cutoff(now=None):
    return (now or timezone.now()) - timedelta(days=OVERDUE_DAYS)


def with_paid_ref(qs):
    """``paid_ref``: the last payment, or the day it was created before the first one."""
    return qs.annotate(paid_ref=Coalesce(F('last_payment_date'), F('created_at')))


def status_q(status, now=None):
    """A filter for one status (on a queryset from :func:`with_paid_ref`)."""
    cutoff = overdue_cutoff(now)
    return {
        'active': Q(is_active=True, paid_ref__gte=cutoff),
        'overdue': Q(is_active=True, paid_ref__lt=cutoff),
        'cancelled': Q(is_active=False) & PAID,
        'unfinished': Q(is_active=False, last_payment_date__isnull=True)
                      & (Q(payfast_token__isnull=True) | Q(payfast_token='')),
    }[status]


def attention_q(model):
    """None for a plan without call-outs (nothing of it ever needs attention)."""
    return Q(is_active=True, call_out_balance__gte=1) if model.has_callouts else None


def status_of(sub, now=None):
    if sub.is_active:
        paid_ref = sub.last_payment_date or sub.created_at
        return 'active' if paid_ref >= overdue_cutoff(now) else 'overdue'
    return 'cancelled' if sub.ever_paid else 'unfinished'


def callouts(sub):
    return sub.call_out_balance if sub.has_callouts else None


def needs_attention(sub):
    return bool(sub.is_active and sub.has_callouts and sub.call_out_balance >= 1)


def is_critical(sub):
    return needs_attention(sub) and sub.call_out_balance >= CRITICAL_CALLOUTS
