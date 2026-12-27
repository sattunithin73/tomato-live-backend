from .base import *  # noqa: F403

if len(SECRET_KEY) < 50 or SECRET_KEY.startswith("local-development"):  # noqa: F405
    raise ImproperlyConfigured("Set a strong DJANGO_SECRET_KEY for production")  # noqa: F405
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:  # noqa: F405
    raise ImproperlyConfigured("Set explicit DJANGO_ALLOWED_HOSTS for production")  # noqa: F405
if not DATABASES["default"]["PASSWORD"] or DATABASES["default"]["PASSWORD"].startswith("local-development"):  # noqa: F405
    raise ImproperlyConfigured("Set a production POSTGRES_PASSWORD")  # noqa: F405
if len(JWT_SIGNING_KEY) < 32 or JWT_SIGNING_KEY == SECRET_KEY:  # noqa: F405
    raise ImproperlyConfigured("Set a separate, strong JWT_SIGNING_KEY for production")  # noqa: F405

DEBUG = False
SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)  # noqa: F405
SECURE_REDIRECT_EXEMPT = [r"^health$", r"^ready$"]
if env_bool("DJANGO_TRUST_PROXY"):  # noqa: F405
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = False
