"""
What the staff dashboard adds to the two website subscription models.

``StaffSubscription`` is an abstract base for
``apps.subscription.Subscription`` (Inverter & Battery Monitoring Plan) and
``apps.request_solar_cleaning.Subscription`` (Solar & Inverter Maintenance
Plan): the archive fields, the staff ``comments`` and the auto-archive rule.
This app has no tables of its own.
"""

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
