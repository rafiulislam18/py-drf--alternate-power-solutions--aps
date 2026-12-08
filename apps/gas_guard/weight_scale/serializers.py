from django.conf import settings
from rest_framework import serializers

from .models import ScaleDevice, WeightReading
from .services import hours, offline_after, recent_readings, report_interval, site_health


class WeightReadingIngestSerializer(serializers.ModelSerializer):
    """
    Validates an incoming reading from a device.

    ``device`` is intentionally omitted — it is taken from the authenticated
    request in the view, so a device can never write a reading against another
    device's id.
    """

    class Meta:
        model = WeightReading
        fields = [
            'weight',
            'unit',
            'raw_value',
            'battery_voltage',
            'rssi_dbm',
            'captured_at',
        ]


class WeightReadingSerializer(serializers.ModelSerializer):
    """Read-only representation for dashboards / staff consumption."""

    device_id = serializers.CharField(source='device.device_id', read_only=True)

    class Meta:
        model = WeightReading
        fields = [
            'id',
            'device_id',
            'weight',
            'unit',
            'raw_value',
            'battery_voltage',
            'rssi_dbm',
            'captured_at',
            'received_at',
        ]
        read_only_fields = fields


class ScaleDeviceSerializer(serializers.ModelSerializer):
    # NB: api_key is deliberately never exposed through the API.
    class Meta:
        model = ScaleDevice
        fields = [
            'id',
            'device_id',
            'name',
            'location',
            'owner',
            'tare_kg',
            'full_gas_kg',
            'is_active',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']


class AdminScaleDeviceSerializer(serializers.ModelSerializer):
    """
    Staff-facing device representation — includes the API key.

    The owner-facing ``ScaleDeviceSerializer`` deliberately hides ``api_key``;
    this one exposes it because registering a device means handing that key to
    whoever flashes the hardware. Only ever served from staff-only endpoints.
    """

    owner_email = serializers.CharField(source='owner.email', read_only=True, default=None)
    reading_count = serializers.SerializerMethodField()
    last_reading_at = serializers.SerializerMethodField()

    class Meta:
        model = ScaleDevice
        fields = [
            'id',
            'device_id',
            'name',
            'location',
            'owner',
            'owner_email',
            'tare_kg',
            'full_gas_kg',
            'api_key',
            'is_active',
            'created_at',
            'reading_count',
            'last_reading_at',
        ]
        # api_key is generated server-side and rotated via its own endpoint —
        # never set or changed by a normal write.
        read_only_fields = ['id', 'created_at', 'api_key']

    # Cylinder profile: gas = scale weight − tare; % full = gas ÷ full gas.
    def validate_tare_kg(self, value):
        if not (0 <= value <= 200):
            raise serializers.ValidationError('Tare must be between 0 and 200 kg.')
        return value

    def validate_full_gas_kg(self, value):
        if not (0 < value <= 200):
            raise serializers.ValidationError('Full gas must be more than 0 and at most 200 kg.')
        return value

    def get_reading_count(self, obj):
        count = getattr(obj, '_n', None)  # annotated by the list view
        return obj.readings.count() if count is None else count

    def get_last_reading_at(self, obj):
        latest = self._latest(obj)
        return latest.received_at.isoformat() if latest else None

    @staticmethod
    def _recent(obj):
        """The newest readings (newest first), fetched once per site: the latest and the interval."""
        if not hasattr(obj, '_recent_readings'):
            obj._recent_readings = recent_readings(obj)
        return obj._recent_readings

    @classmethod
    def _latest(cls, obj):
        recent = cls._recent(obj)
        return recent[0] if recent else None

    def to_representation(self, instance):
        # The site's status, by the same rules as the client dashboard and the
        # alerts (services.site_health): gas figures are null when offline or
        # on a scale error. ``subscription`` is the billing state
        # (active / overdue / cancelled / none).
        from apps.gas_guard.subscription.models import billing_status

        data = super().to_representation(instance)
        latest = self._latest(instance)
        interval = report_interval(self._recent(instance))
        health = site_health(instance, latest, interval=interval)
        subs = list(instance.subscriptions.all())  # at most one; prefetched in the list
        data.update({
            'status': health['status'],
            'weight_kg': health['weightKg'],
            'gas_kg': health['gasKg'],
            'gas_pct': health['gasPct'],
            # Per site: how often it usually reports, and so when it counts as offline.
            'report_interval_hours': hours(interval),
            'offline_after_hours': hours(offline_after(interval)),
            'offline_min_hours': settings.GAS_GUARD_OFFLINE_AFTER_HOURS,
            'rssi_dbm': latest.rssi_dbm if latest else None,
            'battery_voltage': (
                float(latest.battery_voltage)
                if latest and latest.battery_voltage is not None else None
            ),
            'subscription': billing_status(subs[0] if subs else None),
        })
        return data
