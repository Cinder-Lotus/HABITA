"""Settings shared by every environment.

All environment-specific values and every secret come from environment
variables. Nothing in this module may be a credential.
"""

import os
from collections.abc import Mapping
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def env(name: str, default: str | None = None) -> str:
    """Return an environment variable, or fail clearly if it is required."""
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise ImproperlyConfigured(f"Missing required environment variable: {name}")
    return value


def env_flag(name: str) -> bool:
    """Return an optional true/false environment variable; unset means false.

    Only "true" and "false" (any case) are accepted, so a typo never enables
    a feature by accident.
    """
    value = os.environ.get(name, "").strip().lower()
    if value in ("", "false"):
        return False
    if value == "true":
        return True
    raise ImproperlyConfigured(f"{name} must be 'true' or 'false'.")


def env_list(name: str, default: str | None = None) -> list[str]:
    """Return a comma-separated environment variable as a list."""
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


# Non-secret connection defaults for a developer machine, shared by the
# development and test settings. Production defines every value explicitly.
LOCAL_DATABASE_DEFAULTS = {
    "name": "habita_db",
    "user": "habita_dev",
    "host": "localhost",
    "port": "5432",
}


def database_settings(
    *,
    name: str | None = None,
    user: str | None = None,
    host: str | None = None,
    port: str | None = None,
) -> dict:
    """Build the PostgreSQL configuration.

    Keyword arguments are per-environment defaults for non-secret values.
    The password has no default and is always read from the environment.
    """
    db_name = env("HABITA_DB_NAME", name)
    return {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": db_name,
            "USER": env("HABITA_DB_USER", user),
            "PASSWORD": env("HABITA_DB_PASSWORD"),
            "HOST": env("HABITA_DB_HOST", host),
            "PORT": env("HABITA_DB_PORT", port),
            # Tests never touch the main database: they use a separate one
            # that the test runner creates and destroys.
            "TEST": {"NAME": f"test_{db_name}"},
        }
    }


# Private evidence storage (SPEC-E3, section 6; ADR-0003). Each environment
# has its own root, identified by a marker that only init_evidence_root
# writes; loading the settings never creates any directory.
EVIDENCE_STORAGE_BACKEND = "inspections.evidence_storage.PrivateEvidenceStorage"
# Roots of other environments that this environment's root must never overlap
# (the test settings list the development roots of the machine).
HABITA_EVIDENCE_OTHER_ROOTS: list[str] = []
# External ffprobe for video validation (SPEC-E3, section 7.2): an absolute path,
# never looked up in PATH. Unset means videos cannot be validated (fail closed).
HABITA_FFPROBE_PATH = os.environ.get("HABITA_FFPROBE_PATH", "")


def default_development_evidence_root(
    environ: Mapping[str, str] = os.environ,
    *,
    windows: bool = os.name == "nt",
    home: Path | None = None,
) -> Path:
    """Default development root: local application data, outside the repository."""
    if windows:
        local_app_data = environ.get("LOCALAPPDATA")
        if not local_app_data:
            raise ImproperlyConfigured("LOCALAPPDATA is not defined; set HABITA_EVIDENCE_ROOT explicitly.")
        return Path(local_app_data) / "Habita" / "evidence" / "development"
    data_home = environ.get("XDG_DATA_HOME") or str((home or Path.home()) / ".local" / "share")
    return Path(data_home) / "habita" / "evidence" / "development"


def storages_settings(evidence_root: Path | str) -> dict:
    """Django's default storages plus the private evidence alias, which has no public URL."""
    return {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        "evidence": {"BACKEND": EVIDENCE_STORAGE_BACKEND, "OPTIONS": {"location": str(evidence_root)}},
    }


INSTALLED_APPS = [
    "accounts.apps.HabitaAdminConfig",  # django.contrib.admin with HABITA's site (TA12)
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "audit",
    "core",
    "properties",
    "inspections",
]

# Custom user model, defined before the first migration (SPEC-E1, TA3).
AUTH_USER_MODEL = "accounts.User"

# The throttling backend only refuses locked-out logins (SPEC-E1, section 5.3);
# ModelBackend authenticates.
AUTHENTICATION_BACKENDS = [
    "accounts.login_throttling.LoginThrottlingBackend",
    "django.contrib.auth.backends.ModelBackend",
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:home"
LOGOUT_REDIRECT_URL = "accounts:login"

# Demonstration verdict authorization command (SPEC-E2, section 9). Off in
# every environment; only the development settings may turn it on, and only
# when HABITA_DEMO_VERDICT_AUTHORIZATION_ENABLED is explicitly "true".
DEMO_VERDICT_AUTHORIZATION_ENABLED = False

# Fictional demonstration data (SPEC-E4, section 7): off everywhere; only the
# development settings may enable `seed_demo`. The password of the demo
# accounts comes from HABITA_DEMO_PASSWORD and is never versioned.
DEMO_DATA_ENABLED = False
DEMO_PASSWORD = ""

# Backups (SPEC-E4, section 5): PostgreSQL client tools and the backup root,
# both absolute paths outside the repository. Empty means not configured.
PG_BIN_DIR = os.environ.get("HABITA_PG_BIN_DIR", "")
BACKUP_ROOT = os.environ.get("HABITA_BACKUP_ROOT", "")

# Session duration (SPEC-E1, section 5.2), enforced by SessionTimeoutMiddleware.
HABITA_SESSION_IDLE_TIMEOUT = int(env("HABITA_SESSION_IDLE_TIMEOUT_MINUTES", "30")) * 60
HABITA_SESSION_ABSOLUTE_TIMEOUT = int(env("HABITA_SESSION_ABSOLUTE_TIMEOUT_HOURS", "12")) * 3600
# Renewing on every request would let automatic requests extend sessions.
SESSION_SAVE_EVERY_REQUEST = False
# No session (cookie or database row) outlives the absolute limit.
SESSION_COOKIE_AGE = HABITA_SESSION_ABSOLUTE_TIMEOUT

PASSWORD_MIN_LENGTH = 12  # SPEC-E1, section 5.4

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": PASSWORD_MIN_LENGTH},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # Wraps the session, login and password redirects below for HTMX requests.
    "core.middleware.HtmxNavigationMiddleware",
    "accounts.cache_policy.NoStoreForAuthenticatedMiddleware",
    "accounts.session_policy.SessionTimeoutMiddleware",
    # Every view requires a session unless marked login_not_required (TA9).
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "accounts.password_policy.PasswordChangeRequiredMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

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
                # Domain apps add their entries to the shared navigation (core stays domain-free).
                "inspections.context_processors.navigation",
            ],
        },
    },
]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "es-co"
TIME_ZONE = "America/Bogota"
USE_I18N = True
USE_TZ = True

X_FRAME_OPTIONS = "DENY"

# At most 10 files per request (SPEC-E3, section 7.3); no view received files before E3.
DATA_UPLOAD_MAX_NUMBER_FILES = 10

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
