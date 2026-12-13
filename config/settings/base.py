"""Settings shared by every environment.

Environment-specific modules (dev, prod, test) import * from here and override.
Nothing in this file may assume a particular environment is active.
"""

from datetime import timedelta
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    # Long enough to sign JWTs properly; prod supplies a real key and
    # check --deploy fails on a short one.
    default="insecure-development-key-do-not-use-in-production-0123456789abcdef",
)
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "drf_spectacular",
    "django_filters",
    "django_htmx",
]

LOCAL_APPS = [
    "apps.common",
    "apps.accounts",
    "apps.grading",
    "apps.content",
    "apps.vocabulary",
    "apps.writing",
    "apps.speaking",
    "apps.attempts",
    "apps.analytics",
    "apps.courses",
    "apps.tracking",
    "apps.telegram_auth",
    "apps.dashboard",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Staff activity log: remembers the request so model signals know the actor.
    "apps.dashboard.audit.AuditMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "apps.common.middleware.PrivateByDefaultCacheMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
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

DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres://localhost/ieltsmock",
    ),
}
DATABASES["default"]["ATOMIC_REQUESTS"] = False
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)

# Set before the first migration. Changing AUTH_USER_MODEL later is extremely painful.
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = env("DJANGO_TIME_ZONE", default="UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

# Audio uploads are capped in the upload validator; these are the hard transport limits.
DATA_UPLOAD_MAX_MEMORY_SIZE = 26 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticatedOrReadOnly",
    ],
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        # Content reads are mostly 304s, so the anonymous ceiling can be
        # generous; the tighter scopes below are what actually matter.
        "anon": "240/min",
        "user": "600/min",
        "events": "60/min",
        # Credential endpoints: slow enough that guessing is impractical,
        # loose enough that a person mistyping twice is not locked out.
        "auth": "10/min",
        "write": "60/min",
    },
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "IELTS Mock API",
    "DESCRIPTION": "Content, attempts and progress API for the PrepPath IELTS SPA.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
}

# --- JWT ---------------------------------------------------------------------
# The SPA lives on *.vercel.app, which is on the Public Suffix List, so it can
# never share a cookie with this host. Hence tokens rather than sessions for the
# API. The refresh token still rides in an httpOnly cookie scoped to the refresh
# endpoint; only the short-lived access token is handled by JavaScript, and it
# is held in memory rather than localStorage.
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_MINUTES", default=15)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("JWT_REFRESH_DAYS", default=30)),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

REFRESH_COOKIE_NAME = "preppath_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth/"
# Cross-site by default because the SPA is on another registrable domain;
# dev overrides this to Lax, where both ends are localhost.
REFRESH_COOKIE_SAMESITE = env("REFRESH_COOKIE_SAMESITE", default="None")
REFRESH_COOKIE_SECURE = env.bool("REFRESH_COOKIE_SECURE", default=True)

# Identifies an anonymous visitor so guest attempts survive a page reload and
# can be claimed on signup.
GUEST_COOKIE_NAME = "preppath_guest"

# --- Telegram login -----------------------------------------------------------
# Passwordless sign-in through the site's Telegram bot. Everything defaults to
# off: with no token the login button hides itself and the start endpoint
# answers 503, so the app runs unchanged where the bot is not configured.
TELEGRAM_BOT_TOKEN = env("TELEGRAM_BOT_TOKEN", default="")
# Optional; read from getMe (and cached) when empty.
TELEGRAM_BOT_USERNAME = env("TELEGRAM_BOT_USERNAME", default="")
# Telegram echoes this in X-Telegram-Bot-Api-Secret-Token on every webhook
# call. Without it the webhook rejects everything.
TELEGRAM_WEBHOOK_SECRET = env("TELEGRAM_WEBHOOK_SECRET", default="")
TELEGRAM_LOGIN_TTL_SECONDS = env.int("TELEGRAM_LOGIN_TTL_SECONDS", default=300)
# Where the bot's "open the site" button points.
FRONTEND_URL = env("FRONTEND_URL", default="https://mock.maqsadsamarkand.uz")
SITE_NAME = env("SITE_NAME", default="PrepPath")
# The cookie binding a login request to the browser that started it. Lax works
# because the SPA and the API share a registrable domain (maqsadsamarkand.uz);
# a cross-site front end such as *.vercel.app would need None.
TELEGRAM_NONCE_COOKIE_SAMESITE = env("TELEGRAM_NONCE_COOKIE_SAMESITE", default="Lax")

# --- AI writing evaluation ------------------------------------------------------
# Claude estimates a band for a submitted essay. Off unless a key is set: with
# no key the evaluate endpoint answers 503 and the SPA hides the feature.
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", default="")
WRITING_AI_MODEL = env("WRITING_AI_MODEL", default="claude-haiku-5-5")
# Per signed-in student, per calendar day (TIME_ZONE). Guests cannot use it.
WRITING_AI_DAILY_LIMIT = env.int("WRITING_AI_DAILY_LIMIT", default=5)
# Across the whole site, per day: a ceiling on the bill if many accounts appear.
WRITING_AI_SITE_DAILY_LIMIT = env.int("WRITING_AI_SITE_DAILY_LIMIT", default=300)
# Seconds per API attempt. With one retry this stays under gunicorn's 60 s.
WRITING_AI_TIMEOUT = env.float("WRITING_AI_TIMEOUT", default=25.0)

CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])
CORS_ALLOWED_ORIGIN_REGEXES = env.list("CORS_ALLOWED_ORIGIN_REGEXES", default=[])

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {"format": "{levelname} {asctime} {name} {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "verbose"},
    },
    "root": {"handlers": ["console"], "level": env("DJANGO_LOG_LEVEL", default="INFO")},
}
