"""
Test settings for Django project.
Optimized for fast test execution with disabled migrations, caching, and security features.
"""

from pathlib import Path
import os

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# SECURITY WARNING: keep the secret key used in production secret!
# Using a dummy key for tests is safe since tests don't require a real secret
SECRET_KEY = 'test-secret-key-do-not-use-in-production'

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = True

ALLOWED_HOSTS = ['*']

# Disable security features for faster tests
SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_BROWSER_XSS_FILTER = False
SECURE_CONTENT_SECURITY_POLICY = False

# CORS settings for testing
CORS_ALLOW_ALL_ORIGINS = True

# Application definition
INSTALLED_APPS = [
    'jazzmin',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'corsheaders',
    'rest_framework',
    'rest_framework_simplejwt.token_blacklist',  # Gas Guard logout blacklists refresh tokens
    'apps.blog',
    'apps.chatbot',
    'apps.client_portal',
    'apps.container_conversion',
    'apps.core',
    'apps.accounts',
    'apps.fault_detection',
    'apps.quote_request',
    'apps.request_solar_cleaning',
    'apps.subscription',
    'apps.subscription_portal',
    'apps.services_and_projects',
    'apps.solar_dashboard',
    'apps.weight_scale',
    'apps.whatsapp_import',
    'apps.subscription_sheet',
    'apps.quote_sheet',
    'apps.solar_estimates',
    'apps.staff',
    'apps.records',
    'apps.jobs',
    'apps.tools',
    'apps.subscription_admin',
    'apps.push',
    'tests.records.testapp',  # test-only trashable models

    # Gas Guard apps — required so config.urls (which eagerly wires the
    # /api/gas-guard/ includes) can be imported during URL resolution; without
    # them any reverse()/resolve() raises "GasGuardUser ... not in INSTALLED_APPS".
    'apps.gas_guard.users',
    'apps.gas_guard.weight_scale',
    'apps.gas_guard.leads',
    'apps.gas_guard.alerts',
    'apps.gas_guard.subscription',
]

MIDDLEWARE = [
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database - Use in-memory SQLite for fast tests
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',  # In-memory database for speed
    }
}

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, 'static'),
]

# Media files (User uploads)
MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# REST Framework Settings
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        # Simplejwt + a password-version check (apps.accounts.authentication).
        'apps.accounts.authentication.DashboardJWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 10,
    'DEFAULT_THROTTLE_RATES': {
        'portal_otp_request': '5/30m',
        'portal_otp_verify': '10/30m',
        'client_portal_ticket_create': '30/h',
        'client_portal_site_write': '30/h',
        'client_portal_message': '120/h',
        'push_write': '30/h',
        'push_test': '10/h',
        'accounts_ip': '30/15m',
        'accounts_email': '5/30m',
        'accounts_password': '10/15m',
        'accounts_appearance': '60/m',
        # Staff/client dashboard password login: per IP and per username.
        'dashboard_login_ip': '30/15m',
        'dashboard_login_user': '10/15m',
        # Gas Guard sign-up / verification codes.
        'gg_code_send': '5/min',
        'gg_code_verify': '10/min',
    },
    'TEST': {
        'DEFAULT_FORMAT': 'json'
    }
}

# JWT Settings for testing. NOTE: lifetimes must be real timedeltas — simplejwt
# raises "Cannot create token with no type or lifetime" when they're None, which
# breaks every test that mints a token (login, Gas Guard auth, etc.).
from datetime import timedelta  # noqa: E402

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=120),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
}

# Logging - Suppress logs during tests
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'null': {
            'class': 'logging.NullHandler',
        },
    },
    'root': {
        'handlers': ['null'],
    },
    'loggers': {
        'django': {
            'handlers': ['null'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'apps': {
            'handlers': ['null'],
            'level': 'DEBUG',
            'propagate': False,
        },
    },
}

# Cache configuration for testing
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'test-cache',
    }
}

# Email backend for testing (console/dummy)
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
# Email addresses several views read from settings when sending notifications.
# Without them those views raise AttributeError and 500 under tests (the console
# backend means nothing is actually sent).
EMAIL_HOST_USER = 'test@example.com'
DEFAULT_FROM_EMAIL = 'test@example.com'
EMAIL_RECIPIENT = 'admin@example.com'

# Base URL for links in emails (account verify/reset links, fault pickups).
# Without it apps.accounts.emails raises AttributeError and the email never goes.
FRONTEND_BASE_URL = 'https://frontend.example'

# Gas Guard low-gas alert levels (same defaults as config/settings.py).
GAS_GUARD_LOW_GAS_THRESHOLD_PCT = 30
GAS_GUARD_CRITICAL_GAS_THRESHOLD_PCT = 10
GAS_GUARD_OFFLINE_AFTER_HOURS = 2
GAS_GUARD_ALLOW_SAMPLE_DATA = False

# Same sign-in backends as production (case-insensitive usernames).
AUTHENTICATION_BACKENDS = [
    'apps.core.backends.CaseInsensitiveModelBackend',
    'django.contrib.auth.backends.ModelBackend',
]

# Celery configuration for testing (synchronous)
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

# Disable migrations for faster tests
class DisableMigrations:
    def __contains__(self, item):
        return True

    def __getitem__(self, item):
        return None


MIGRATION_MODULES = DisableMigrations()

# File upload settings for testing
FILE_UPLOAD_HANDLERS = [
    'django.core.files.uploadhandler.MemoryFileUploadHandler',
]
FILE_UPLOAD_MAX_MEMORY_SIZE = 10485760  # 10 MB

# Optional: Disable some heavy packages for testing
INSTALLED_APPS = [app for app in INSTALLED_APPS if app != 'drf_yasg']

# Chatbot API configuration (dummy values for testing)
CHATBOT_API_KEY = 'test-api-key-do-not-use'
CHATBOT_API_URL = 'https://api.example.com/chat'

# Live ticket chat: one in-memory channel layer for the test process.
ASGI_APPLICATION = 'config.asgi.application'
CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}

# Web push (apps.push): off unless a test sets keys (sending is always mocked).
VAPID_PUBLIC_KEY = ''
VAPID_PRIVATE_KEY = ''
VAPID_SUBJECT = ''
PUSH_ALLOWED_HOST_SUFFIXES = ['.googleapis.com', '.push.apple.com', '.mozilla.com', '.notify.windows.com']
