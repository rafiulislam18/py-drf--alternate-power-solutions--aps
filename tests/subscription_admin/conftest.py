"""Helpers for the staff Subscriptions page tests (apps.subscription_admin)."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ClientProfile
from apps.request_solar_cleaning.models import Client as MaintenanceClient
from apps.request_solar_cleaning.models import Subscription as MaintenanceSub
from apps.staff.models import StaffAccess
from apps.subscription.models import Client as MonitoringClient
from apps.subscription.models import Subscription as MonitoringSub

LIST = '/subscriptions/staff/'


def staff(username, perms=None, superuser=False):
    user = User.objects.create_user(username, is_superuser=superuser)
    ClientProfile.objects.create(user=user, role='admin')
    if perms is not None:
        StaffAccess.objects.create(user=user, permissions=perms)
    return user


def api_as(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


def make_sub(plan='monitoring', name='Robin Fisher', email='robin@example.com', phone='0821234567',
             address='802 Two Oceans Beach, Mouille Point', active=True, paid_days_ago=3, token='tok',
             months=2, callouts=0, created_days_ago=None, **extra):
    """A subscription; ``paid_days_ago=None`` = never paid (no payment date).
    ``active=False, token=''`` and no payment = a checkout that was never finished."""
    client_model, sub_model = ((MonitoringClient, MonitoringSub) if plan == 'monitoring'
                               else (MaintenanceClient, MaintenanceSub))
    client = client_model.objects.filter(email=email).first() \
        or client_model.objects.create(name=name, email=email, phone=phone)
    now = timezone.now()
    fields = dict(client=client, address=address, inverter_type='Deye', is_active=active, payfast_token=token,
                  subscription_length=months,
                  last_payment_date=None if paid_days_ago is None else now - timedelta(days=paid_days_ago),
                  **extra)
    if plan == 'monitoring':
        fields['call_out_balance'] = callouts
    sub = sub_model.objects.create(**fields)
    created = now - timedelta(days=created_days_ago if created_days_ago is not None else (paid_days_ago or 0) + 30)
    sub_model.objects.filter(pk=sub.pk).update(created_at=created)
    sub.refresh_from_db()
    return sub


@pytest.fixture
def boss(db):
    return api_as(staff('boss', superuser=True))


def keys(res):
    return [r['key'] for r in res.data['results']]
