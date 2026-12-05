from django.contrib import admin

from .models import StaffAccess


@admin.register(StaffAccess)
class StaffAccessAdmin(admin.ModelAdmin):
    list_display = ['user', 'role', 'updated_at']
    list_filter = ['role']
    search_fields = ['user__username', 'user__email']
    readonly_fields = ['updated_at']
