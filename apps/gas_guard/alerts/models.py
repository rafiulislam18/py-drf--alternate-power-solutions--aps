from django.db import models

from apps.gas_guard.weight_scale.models import ScaleDevice


class LowGasAlertState(models.Model):
    """
    Tracks whether a site currently has an *active* low-gas alert, so the hourly
    check is edge-triggered: it fires once when a cylinder crosses the low
    threshold and again only after a refill lifts it back above (and it drops
    again). Without this, the hourly task would re-alert every run while a
    cylinder stays low.

    One row per device (a "site"). `is_active` is the low (30%) latch and
    `is_critical` the almost-empty (10%) latch; a critical site is low too.
    """

    device = models.OneToOneField(
        ScaleDevice,
        on_delete=models.CASCADE,
        related_name='low_gas_alert_state',
    )
    # True while the site is below the threshold and has been alerted.
    is_active = models.BooleanField(default=False)
    # True while the site is at/below the critical threshold and has been alerted.
    is_critical = models.BooleanField(default=False)
    # Percentage remaining recorded at the last state change (for the message).
    last_pct = models.IntegerField(null=True, blank=True)
    last_triggered_at = models.DateTimeField(null=True, blank=True)
    last_recovered_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        state = 'ALMOST EMPTY' if self.is_critical else 'LOW' if self.is_active else 'ok'
        return f'{self.device} — {state}'


class LowGasAlertEvent(models.Model):
    """
    One low-gas event for a site, written by the hourly check when it alerts
    (low 30% / gas almost empty 10%) or sees a refill lift a low site back
    above 30%. Feeds "Recent alerts" on the client's dashboard and site page.

    ``owner_notified`` is whether the site was on Monitoring at the time, i.e.
    whether the client got the alert (otherwise only the APS inbox did).
    """

    class Kind(models.TextChoices):
        LOW = 'low', 'Low gas'
        CRITICAL = 'critical', 'Gas almost empty'
        REFILL = 'refill', 'Refilled'

    device = models.ForeignKey(
        ScaleDevice,
        on_delete=models.CASCADE,
        related_name='low_gas_events',
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    pct = models.IntegerField()
    owner_notified = models.BooleanField(default=False)
    created_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.device} — {self.get_kind_display()} at {self.pct}% ({self.created_at:%Y-%m-%d %H:%M})'
