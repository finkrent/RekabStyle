"""
Django settings for the online shop backend.

All sensitive values are read from environment variables (loaded from .env).
See .env.example and docs/configuration.md.
"""
import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(name, default="False"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _env_int(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_list(name, default=""):
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY is not set. See docs/configuration.md.")

DEBUG = _env_bool("DJANGO_DEBUG", "False")
ALLOWED_HOSTS = _env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "rest_framework_simplejwt.token_blacklist",
    "accounts",
    "products",
    "orders",
    "payments",
    "notifications",
    "corsheaders",
]

# CorsMiddleware must sit above anything that can produce a response
# (django-cors-headers requirement); WhiteNoise goes directly after
# SecurityMiddleware. SecurityMiddleware must appear exactly once.
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "config.middleware.TrustedProxyClientIpMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

STATICFILES_STORAGE = (
    "whitenoise.storage.CompressedManifestStaticFilesStorage"
)

# Local development origins; overridable through the environment
# (see .env.example: DJANGO_CORS_ALLOWED_ORIGINS / DJANGO_CORS_TRUSTED_ORIGINS).
CORS_ALLOWED_ORIGINS = _env_list(
    "DJANGO_CORS_ALLOWED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000",
)

CSRF_TRUSTED_ORIGINS = _env_list(
    "DJANGO_CORS_TRUSTED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000",
)

CORS_ALLOW_CREDENTIALS = True

# Only direct peers in this list may supply X-Real-IP. The reverse proxy must
# overwrite that header from its socket's remote address; Django ignores it
# for all other peers.
TRUSTED_PROXY_IPS = _env_list("DJANGO_TRUSTED_PROXY_IPS", "127.0.0.1/32,::1/128")

# Pending gateway sessions older than this are safe to retry. In-flight
# initiation rows with no authority use the same timeout as crash recovery.
# It is also the lifetime of a payment session: the order stays locked (no
# item or delivery-method changes) until it expires.
PAYMENT_PENDING_TIMEOUT_SECONDS = _env_int("PAYMENT_PENDING_TIMEOUT_SECONDS", 1800)
# Extra time after a session expires before `manage.py expire_payments` closes
# it. Closing always starts with a Zibal verification, never with an assumption.
PAYMENT_EXPIRATION_GRACE_PERIOD_SECONDS = _env_int(
    "PAYMENT_EXPIRATION_GRACE_PERIOD_SECONDS", 300
)



ROOT_URLCONF = "config.urls"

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
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("DATABASE_NAME"),
        "USER": os.environ.get("DATABASE_USER"),
        "PASSWORD": os.environ.get("DATABASE_PASSWORD"),
        "HOST": os.environ.get("DATABASE_HOST", "localhost"),
        "PORT": os.environ.get("DATABASE_PORT", "5432"),
    }
}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Tehran"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.AllowAny",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    # OpenAPI 3 schema generation (drf-spectacular) - feeds the Swagger UI
    # served at /api/docs/ in development (see config/urls.py).
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Mimo Shop API",
    "DESCRIPTION": (
        "REST API of the Mimo Shop backend (accounts & OTP auth, product "
        "catalog, orders and payments)."
    ),
    "VERSION": "1.0.0",
    # The schema itself is served by SpectacularAPIView at /api/schema/.
    "SERVE_INCLUDE_SCHEMA": False,
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# The refresh token is delivered to the browser as an httpOnly cookie (the
# SPA only ever holds the short-lived access token in memory). Same-domain
# deployment: SameSite=Strict needs no CORS/CSRF juggling and blocks the
# cookie from ever being attached to cross-site requests.
JWT_REFRESH_COOKIE = {
    "NAME": os.environ.get("JWT_REFRESH_COOKIE_NAME", "refresh_token"),
    "PATH": "/api/v1/accounts/",
    "MAX_AGE": 60 * 60 * 24 * 30,  # matches REFRESH_TOKEN_LIFETIME
    "SECURE": not DEBUG,
    "HTTPONLY": True,
    "SAMESITE": "Strict",
}
OTP_DEBUG_RETURN_CODE = _env_bool("OTP_DEBUG_RETURN_CODE", "False")

# --- OTP configuration ---
OTP = {
    "LENGTH": _env_int("OTP_LENGTH", 6),
    "EXPIRE_SECONDS": _env_int("OTP_EXPIRE_SECONDS", 180),
    "COOLDOWN_SECONDS": _env_int("OTP_COOLDOWN_SECONDS", 90),
    "MAX_REQUESTS_PER_HOUR": _env_int("OTP_MAX_REQUESTS_PER_HOUR", 20),
    "MAX_VERIFY_ATTEMPTS": _env_int("OTP_MAX_VERIFY_ATTEMPTS", 5),
    # Anonymous per-IP cap: rotating phone numbers defeats the per-phone
    # limits, so the request-otp endpoint also throttles by client IP
    # (Django-cache counter, best effort across processes).
    "PER_IP_LIMIT": _env_int("OTP_PER_IP_LIMIT", 30),
}

# --- Website Rules and Regulations ---
# Version identifier recorded with every sign-up consent. Bump this whenever
# the published text changes; the acceptance rows keep the historical value so
# each consent stays attributable to the rules in force at that date.
TERMS = {
    "CURRENT_VERSION": os.environ.get("TERMS_VERSION", "1.0"),
}

# --- Kavenegar (SMS) ---
# All SMS goes through Kavenegar's verify/lookup.json, which can only send
# templates created and approved in the Kavenegar panel; these names must
# match them (see docs/configuration.md for the required placeholders).
KAVENEGAR_API_KEY = os.environ.get("KAVENEGAR_API_KEY", "")
KAVENEGAR_TEMPLATES = {
    "OTP": os.environ.get("KAVENEGAR_OTP_TEMPLATE", "rekab-otp"),
    "ORDER_PAID_CUSTOMER": os.environ.get(
        "KAVENEGAR_ORDER_PAID_CUSTOMER_TEMPLATE", "rekab-order-paid"
    ),
    "ORDER_PAID_ADMIN": os.environ.get(
        "KAVENEGAR_ORDER_PAID_ADMIN_TEMPLATE", "rekab-order-paid-admin"
    ),
    "CUSTOM_ORDER_PAID_ADMIN": os.environ.get(
        "KAVENEGAR_CUSTOM_ORDER_PAID_ADMIN_TEMPLATE", "rekab-custom-order-paid"
    ),
}
ADMIN_PHONE_NUMBER = os.environ.get("ADMIN_PHONE_NUMBER", "")

# --- Zibal (payment) ---
ZIBAL = {
    "MERCHANT": os.environ.get("ZIBAL_MERCHANT", "zibal"),
    "BASE_URL": os.environ.get("ZIBAL_BASE_URL", "https://gateway.zibal.ir"),
    "CALLBACK_URL": os.environ.get("ZIBAL_CALLBACK_URL", ""),
}

# Optional frontend page users are redirected to after payment.
FRONTEND_PAYMENT_RESULT_URL = os.environ.get("FRONTEND_PAYMENT_RESULT_URL", "")

# --- Custom design orders ---
CUSTOM_DESIGN = {
    # Master switch for the checkout custom-design flow. When False the
    # order endpoint drops the design fields entirely (they are ignored,
    # never validated or priced); models, admin, and historical designs
    # keep working. Re-enable with CUSTOM_DESIGN_ENABLED=True - no code
    # changes required.
    "ENABLED": _env_bool("CUSTOM_DESIGN_ENABLED", "False"),
    # Surcharge applied on top of each product's unit price (percent).
    "SURCHARGE_PERCENT": _env_int("CUSTOM_DESIGN_SURCHARGE_PERCENT", 30),
    # Uploaded design images per order.
    "MAX_IMAGES": 3,
    # Per-file size cap (bytes).
    "MAX_IMAGE_BYTES": _env_int("CUSTOM_DESIGN_MAX_IMAGE_BYTES", 5 * 1024 * 1024),
    # Per-image dimension cap (decompression-bomb guard).
    "MAX_IMAGE_DIMENSION": 6000,
    # Internal formats accepted after content sniffing (Pillow names).
    # GIF/SVG intentionally excluded.
    "ALLOWED_FORMATS": ("JPEG", "PNG", "WEBP"),
    "DESCRIPTION_MAX_LENGTH": 2000,
}

# Multipart body limits (defense in depth; the per-image cap above is the
# primary limit). Sized for 3 images + form fields.
FILE_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024

# --- Production security hardening ---
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# Force HTTPS. Tied to DEBUG because Django's test runner always forces
# DEBUG=False: an unconditional redirect turns every test request into a 301.
# Production sets DJANGO_DEBUG=False, so the redirect stays on there.
SECURE_SSL_REDIRECT = not DEBUG

# HSTS: Start with a short period for testing.
SECURE_HSTS_SECONDS = 3600

# Do not apply HSTS to subdomains yet.
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
