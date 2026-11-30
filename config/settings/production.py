"""Production settings. Every value comes from the environment; no defaults."""

from .base import *  # noqa: F403
from .base import database_settings, env, env_list, storages_settings

DEBUG = False

SECRET_KEY = env("HABITA_SECRET_KEY")
ALLOWED_HOSTS = env_list("HABITA_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env_list("HABITA_CSRF_TRUSTED_ORIGINS")

DATABASES = database_settings()

# Unconditional: production never reads HABITA_DEMO_VERDICT_AUTHORIZATION_ENABLED (SPEC-E2, section 9).
DEMO_VERDICT_AUTHORIZATION_ENABLED = False
DEMO_DATA_ENABLED = False  # unconditional: production never seeds demonstration data (RN-13)

# Private evidence root (SPEC-E3, section 6): required, and always the
# production environment whatever HABITA_EVIDENCE_ENVIRONMENT says.
HABITA_EVIDENCE_ENVIRONMENT = "production"
STORAGES = storages_settings(env("HABITA_EVIDENCE_ROOT"))

# HTTPS only.
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31536000  # one year, in seconds
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_SECURE = True

# Basic observability (SPEC-E4, RE4-12): application errors go to the console
# (collected by the process manager) at ERROR level. Records carry the path and
# the traceback, never request bodies, sessions or secrets; nothing below ERROR.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain", "level": "ERROR"}},
    "loggers": {
        "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "inspections": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "accounts": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "audit": {"handlers": ["console"], "level": "ERROR", "propagate": False},
    },
}
