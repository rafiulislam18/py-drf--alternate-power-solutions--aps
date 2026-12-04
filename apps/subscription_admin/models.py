"""
What the staff dashboard adds to the two website subscription models.

``StaffSubscription`` is an abstract base for
``apps.subscription.Subscription`` (Inverter & Battery Monitoring Plan) and
``apps.request_solar_cleaning.Subscription`` (Solar & Inverter Maintenance
Plan): the archive fields, the staff ``comments`` and the auto-archive rule.
Its one table, ``CallOutUse``, records each free call-out used so a mistake
can be undone (once).
"""

from django.conf import settings
from django.db import models

from apps.records.models import ArchivableModel


class StaffSubscription(ArchivableModel):
    """Archive + staff comments for a website subscription.

    A subclass sets ``plan_key`` (the sheet's key prefix, ``monitoring`` /
    ``maintenance``), ``plan_label`` and ``has_callouts`` (only the monitoring
    plan has free call-outs).

    Auto-archive rule: CANCELLED = inactive after being paid at least once
    (a PayFast cancel, or the customer cancelling in the portal). A new payment
    makes it active again, which unarchives an automatically archived one.
    The rule runs where those things happen: the PayFast notifications and the
    customer's cancel (``apps.subscription_admin.events``).
    """

    audit_section = 'subscriptions'
    # The PayFast token is the key to the recurring payment: never in the history.
    audit_exclude = {'payfast_token'}

    plan_key = ''
    plan_label = ''
    has_callouts = False

    staff_comments = models.TextField('comments', blank=True, default='')

    class Meta:
        abstract = True

    @property
    def ever_paid(self):
        """A first payment came in: PayFast only sends the token with it."""
        return bool(self.payfast_token) or self.last_payment_date is not None

    @property
    def key(self):
        """The Operations sheet's key, e.g. ``monitoring:157``."""
        return f'{self.plan_key}:{self.pk}'

    def auto_archive_note(self):
        return 'cancelled' if not self.is_active and self.ever_paid else None

    def auto_unarchive_note(self):
        return 'a new payment came in'

    def __str__(self):
        name = (self.client.name if self.client_id and self.client else '') or self.address or 'No client'
        return f'{name} ({self.key})'


class CallOutUse(models.Model):
    """One free call-out used ("Use a call-out" on the Subscriptions page).

    The subscription's history holds the readable entry (``audit_entry_id``);
    this row is what lets that one use be undone, once: ``undone_at`` is set
    under a row lock, so two clicks can't add the call-out back twice. Only
    monitoring-plan subscriptions have call-outs; the row points at one by
    plan key + id (the two plans' tables share id ranges).
    """

    plan = models.CharField(max_length=20)
    subscription_id = models.PositiveIntegerField()
    # The "Call-out used" history entry (no FK: audit history is append-only).
    audit_entry_id = models.PositiveBigIntegerField(null=True, blank=True)
    used_for = models.CharField(max_length=200)
    note = models.CharField(max_length=500, blank=True)
    # Paid months when it was used: once a later 12-month payment has reset the
    # balance to 2, adding this one back would give a call-out that was never earned.
    months_at_use = models.PositiveIntegerField(default=0)
    used_at = models.DateTimeField(auto_now_add=True)
    used_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')
    undone_at = models.DateTimeField(null=True, blank=True)
    undone_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='+')

    class Meta:
        ordering = ['-used_at', '-id']
        indexes = [models.Index(fields=['plan', 'subscription_id'])]
        verbose_name = 'call-out used'
        verbose_name_plural = 'call-outs used'

    def __str__(self):
        return f'{self.plan}:{self.subscription_id} · {self.used_for}'

    def undo_blocked_reason(self, sub):
        """Why this use can't be undone now, or ''."""
        if self.undone_at:
            return 'This call-out use was already undone.'
        if sub.subscription_length // 12 > self.months_at_use // 12:
            return ('The free call-outs were renewed (12 more paid months) after this use, '
                    'so it can’t be undone.')
        return ''
