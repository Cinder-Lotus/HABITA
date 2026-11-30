"""Local development settings. Never use in production."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import (
    LOCAL_DATABASE_DEFAULTS,
    database_settings,
    default_development_evidence_root,
    env,
    env_flag,
    env_list,
    storages_settings,
)

DEBUG = True

# Development-only fallback; production requires HABITA_SECRET_KEY.
SECRET_KEY = env("HABITA_SECRET_KEY", "django-insecure-development-only-not-a-secret")

ALLOWED_HOSTS = env_list("HABITA_ALLOWED_HOSTS", "localhost,127.0.0.1")

DATABASES = database_settings(**LOCAL_DATABASE_DEFAULTS)

# Development or demonstration databases only, never real institutional data (RN-13).
DEMO_VERDICT_AUTHORIZATION_ENABLED = env_flag("HABITA_DEMO_VERDICT_AUTHORIZATION_ENABLED")
DEMO_DATA_ENABLED = env_flag("HABITA_DEMO_DATA_ENABLED")
DEMO_PASSWORD = os.environ.get("HABITA_DEMO_PASSWORD", "")
BACKUP_ROOT = os.environ.get("HABITA_BACKUP_ROOT") or str(Path(os.environ.get("LOCALAPPDATA", Path.home())) / "HabitaBackups")

# Private evidence root (SPEC-E3, section 6). A demonstration database needs
# its own explicit root (RN-13): it never falls back to the development one.
DEVELOPMENT_EVIDENCE_ENVIRONMENTS = ("development", "demonstration")
HABITA_EVIDENCE_ENVIRONMENT = env("HABITA_EVIDENCE_ENVIRONMENT", "development")
if HABITA_EVIDENCE_ENVIRONMENT not in DEVELOPMENT_EVIDENCE_ENVIRONMENTS:
    raise ImproperlyConfigured("HABITA_EVIDENCE_ENVIRONMENT must be 'development' or 'demonstration'.")
if HABITA_EVIDENCE_ENVIRONMENT == "demonstration":
    _evidence_root = env("HABITA_EVIDENCE_ROOT")
else:
    _evidence_root = env("HABITA_EVIDENCE_ROOT", str(default_development_evidence_root()))
STORAGES = storages_settings(_evidence_root)
