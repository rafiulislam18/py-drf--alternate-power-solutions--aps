from django.contrib import admin

from .models import LowGasAlertEvent, LowGasAlertState


@admin.register(LowGasAlertState)
class LowGasAlertStateAdmin(admin.ModelAdmin):
    list_display = ['device', 'is_active', 'last_pct', 'last_triggered_at', 'last_recovered_at']
    list_filter = ['is_active']
    search_fields = ['device__name', 'device__device_id']
    readonly_fields = ['device', 'is_active', 'last_pct', 'last_triggered_at',
                       'last_recovered_at', 'updated_at']


@admin.register(LowGasAlertEvent)
class LowGasAlertEventAdmin(admin.ModelAdmin):
    list_display = ['device', 'kind', 'pct', 'owner_notified', 'created_at']
    list_filter = ['kind', 'owner_notified']
    search_fields = ['device__name', 'device__device_id']
    readonly_fields = ['device', 'kind', 'pct', 'owner_notified', 'created_at']
