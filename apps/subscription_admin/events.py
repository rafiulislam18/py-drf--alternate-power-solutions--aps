"""
History entries and the auto-archive rule for what happens to a subscription
outside the dashboard: PayFast payments and cancellations (the ITN handlers in
``apps.subscription`` / ``apps.request_solar_cleaning``) and the customer's own
cancel (``apps.subscription_portal.cancellation``).

Each takes ``met_before`` = ``archive.meets_auto_rule(sub)`` from BEFORE the
change, so the rule only acts on a transition (see ``apps.records.archive``):
a cancel archives it ("Archived automatically: cancelled"); a new payment on
an automatically archived one brings it back. The automatic archive is always
done by the system, never in the customer's name.

They never raise: a history entry must not break a PayFast notification.
"""

import logging

from apps.records import archive, audit

logger = logging.getLogger(__name__)


def _auto_archive(sub, met_before):
    archive.apply_auto_archive(sub, met_before, None)


def payment_received(sub, met_before, amount='', callouts_before=None):
    """A COMPLETE PayFast payment was applied to ``sub`` (already saved)."""
    try:
        parts = [f'R{amount}' if amount else '', f'month {sub.subscription_length}']
        changes = None
        if sub.has_callouts and callouts_before is not None and sub.call_out_balance != callouts_before:
            parts.append(f'{sub.call_out_balance} free call-outs earned')
            changes = {'call_out_balance': audit.change('Call-out balance', str(callouts_before),
                                                        str(sub.call_out_balance))}
        audit.log(None, 'payment_received', sub, changes=changes, summary=' · '.join(p for p in parts if p))
        _auto_archive(sub, met_before)
    except Exception:  # pragma: no cover - logged, never breaks the ITN
        logger.exception('Subscription history failed for %s', sub.key)


def cancelled(sub, met_before, user=None, summary=''):
    """``sub`` was cancelled (already saved): at PayFast, or by the customer."""
    try:
        audit.log(user, 'cancelled', sub, summary=summary)
        _auto_archive(sub, met_before)
    except Exception:  # pragma: no cover - logged, never breaks the cancel
        logger.exception('Subscription history failed for %s', sub.key)
