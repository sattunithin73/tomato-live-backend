import os
import math
from datetime import timedelta
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv
from .database import database_from_url

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env", override=False)


def env_bool(name, default=False):
    value = os.getenv(name, str(default)).strip().lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    raise ImproperlyConfigured(f"{name} must be a boolean")


def env_list(name, default=""):
    return [value.strip() for value in os.getenv(name, default).split(",") if value.strip()]


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
DEBUG = False
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", os.getenv("DJANGO_ALLOWED_HOSTS", ""))
RENDER_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
if RENDER_HOSTNAME and RENDER_HOSTNAME not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(RENDER_HOSTNAME)
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "apps.accounts",
    "apps.orders",
    "apps.riders",
    "apps.dispatch",
    "apps.tracking",
    "apps.payments",
    "apps.support",
    "apps.evaluation",
    "apps.demo",
    "apps.common",
]

MIDDLEWARE = [
    "apps.common.errors.APIErrorMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "apps.common.static_middleware.static_middleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"
APPEND_SLASH = False

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("POSTGRES_DB", "tomato_live"),
        "USER": os.getenv("POSTGRES_USER", "tomato"),
        "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
        "HOST": os.getenv("POSTGRES_HOST", "localhost"),
        "PORT": os.getenv("POSTGRES_PORT", "5432"),
        # Persistent Django connections are disabled under ASGI.
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"connect_timeout": 5},
    }
}
if os.getenv("DATABASE_URL"):
    DATABASES["default"] = database_from_url(os.environ["DATABASE_URL"])

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_LOCATION_PREFIX = os.getenv("REDIS_LOCATION_PREFIX", "tomato:locations")
try:
    DISPATCH_RADIUS_KM = float(os.getenv("DISPATCH_RADIUS_KM", "5"))
except ValueError as exc:
    raise ImproperlyConfigured("DISPATCH_RADIUS_KM must be a number") from exc
if not math.isfinite(DISPATCH_RADIUS_KM) or not 0 < DISPATCH_RADIUS_KM <= 100:
    raise ImproperlyConfigured("DISPATCH_RADIUS_KM must be greater than zero and at most 100")


def positive_setting(name, default, maximum):
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ImproperlyConfigured(f"{name} must be a number") from exc
    if not math.isfinite(value) or not 0 < value <= maximum:
        raise ImproperlyConfigured(f"{name} must be positive and at most {maximum}")
    return value


def positive_integer_setting(name, default, maximum):
    value = positive_setting(name, default, maximum)
    if not value.is_integer():
        raise ImproperlyConfigured(f"{name} must be a positive integer")
    return int(value)


ENABLE_RATE_LIMITING = env_bool("ENABLE_RATE_LIMITING")
RATE_LIMIT_FAIL_OPEN = env_bool("RATE_LIMIT_FAIL_OPEN", True)
RATE_LIMIT_WINDOW_SECONDS = positive_integer_setting("RATE_LIMIT_WINDOW_SECONDS", 60, 3600)
RATE_LIMIT_USER = positive_integer_setting("RATE_LIMIT_USER", 1200, 100000)
RATE_LIMIT_DEFAULT = positive_integer_setting("RATE_LIMIT_DEFAULT", 600, 100000)
RATE_LIMIT_LOCATION = positive_integer_setting("RATE_LIMIT_LOCATION", 120, 100000)
RATE_LIMIT_OFFERS = positive_integer_setting("RATE_LIMIT_OFFERS", 240, 100000)
RATE_LIMIT_AUTH = positive_integer_setting("RATE_LIMIT_AUTH", 60, 100000)
RATE_LIMIT_WEBHOOK = positive_integer_setting("RATE_LIMIT_WEBHOOK", 1200, 100000)
RATE_LIMIT_EVAL = positive_integer_setting("RATE_LIMIT_EVAL", 60, 100000)
RATE_LIMIT_SUPPORT = positive_integer_setting("RATE_LIMIT_SUPPORT", 60, 100000)
RATE_LIMIT_TRACK = positive_integer_setting("RATE_LIMIT_TRACK", 120, 100000)

ENABLE_ROUTE_BATCHING = env_bool("ENABLE_ROUTE_BATCHING")
BATCH_PICKUP_GAP_KM = positive_setting("BATCH_PICKUP_GAP_KM", 1.0, 20)
BATCH_DELIVERY_GAP_KM = positive_setting("BATCH_DELIVERY_GAP_KM", 1.5, 20)
BATCH_MAX_DETOUR_KM = positive_setting("BATCH_MAX_DETOUR_KM", 2.0, 20)
BATCH_EXTRA_PICKUP_KM = positive_setting("BATCH_EXTRA_PICKUP_KM", .5, 10)

ENABLE_SURGE_PRIORITY = env_bool("ENABLE_SURGE_PRIORITY")
SURGE_LOOKAHEAD_JOBS = positive_integer_setting("SURGE_LOOKAHEAD_JOBS", 16, 64)
SURGE_MAX_CELLS = positive_integer_setting("SURGE_MAX_CELLS", 4, 8)
SURGE_CELL_DEGREES = positive_setting("SURGE_CELL_DEGREES", .01, .1)
SURGE_RADIUS_KM = positive_setting("SURGE_RADIUS_KM", 2, 100)
SURGE_RIDER_LIMIT = positive_integer_setting("SURGE_RIDER_LIMIT", 100, 256)
SURGE_STARVATION_SECONDS = positive_integer_setting("SURGE_STARVATION_SECONDS", 15, 300)


TRACKING_AVERAGE_SPEED_KMH = positive_setting("TRACKING_AVERAGE_SPEED_KMH", 25, 120)
TRACKING_ROAD_MULTIPLIER = positive_setting("TRACKING_ROAD_MULTIPLIER", 1.3, 5)
if TRACKING_ROAD_MULTIPLIER < 1:
    raise ImproperlyConfigured("TRACKING_ROAD_MULTIPLIER must be at least 1")
TRACKING_HEARTBEAT_SECONDS = 15
TRACKING_RECONCILE_SECONDS = 10
# Optional local compatibility mode for environments that block nonblocking TCP connect.
TRACKING_CONNECT_IN_THREAD = env_bool("TRACKING_CONNECT_IN_THREAD", False)
CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL}}
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework_simplejwt.authentication.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": ["apps.common.throttling.EndpointThrottle"],
    "EXCEPTION_HANDLER": "apps.common.errors.api_exception_handler",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
}
JWT_SIGNING_KEY = os.getenv("JWT_SIGNING_KEY", "")
if JWT_SIGNING_KEY:
    SIMPLE_JWT["SIGNING_KEY"] = JWT_SIGNING_KEY
SPECTACULAR_SETTINGS = {
    "TITLE": "Tomato Live API",
    "DESCRIPTION": "Order dispatch and live tracking backend. Identity and evaluation actors available.",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "POSTPROCESSING_HOOKS": ["drf_spectacular.hooks.postprocess_schema_enums", "apps.tracking.schema.add_tracking_endpoint", "apps.common.throttling.add_rate_limit_schema"],
    "ENUM_NAME_OVERRIDES": {
        "OrderStatusEnum": ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"],
        "PaymentStatusEnum": ["PAID", "UNPAID"],
        "WebhookPaymentStatusEnum": ["PAID"],
        "PaymentEventResultEnum": ["processed", "duplicate"],
        "AcceptedOfferStatusEnum": ["ACCEPTED"],
    },
}

ENABLE_EVAL_ACTORS = env_bool("ENABLE_EVAL_ACTORS")
PAYMENT_WEBHOOK_SECRET = os.getenv("PAYMENT_WEBHOOK_SECRET", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
SUPPORT_AI_PROVIDER = os.getenv("SUPPORT_AI_PROVIDER", "openai").strip().lower()
if SUPPORT_AI_PROVIDER not in {"openai", "groq"}:
    raise ImproperlyConfigured("SUPPORT_AI_PROVIDER must be openai or groq")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
SUPPORT_AI_TIMEOUT_SECONDS = positive_setting("SUPPORT_AI_TIMEOUT_SECONDS", 8, 30)
SUPPORT_RESTAURANT_ACCEPT_MINUTES = positive_setting("SUPPORT_RESTAURANT_ACCEPT_MINUTES", 5, 1440)
SUPPORT_PREPARATION_MINUTES = positive_setting("SUPPORT_PREPARATION_MINUTES", 25, 1440)
SUPPORT_DISPATCH_MINUTES = positive_setting("SUPPORT_DISPATCH_MINUTES", 2, 1440)
SUPPORT_PICKUP_MINUTES = positive_setting("SUPPORT_PICKUP_MINUTES", 10, 1440)
SUPPORT_DELIVERY_MINUTES = positive_setting("SUPPORT_DELIVERY_MINUTES", 45, 1440)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"dispatch_console": {"class": "logging.StreamHandler"}},
    "loggers": {"apps.dispatch": {"handlers": ["dispatch_console"], "level": "INFO", "propagate": False}},
}
