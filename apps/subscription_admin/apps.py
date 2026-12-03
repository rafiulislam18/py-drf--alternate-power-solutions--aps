from django.apps import AppConfig


class SubscriptionAdminConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.subscription_admin'
    verbose_name = 'Subscriptions (staff dashboard)'
