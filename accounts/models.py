from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.contrib.auth.validators import ASCIIUsernameValidator
from django.contrib.postgres.fields import ArrayField
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.functions import Lower

# Upper bounds only. The institution's definitive format rules for the ID are
# pending (SPEC-E1, section 5.1), so no format is validated yet.
INSTITUTIONAL_ID_MAX_LENGTH = 32
ROLE_MAX_LENGTH = 20
USERNAME_MAX_LENGTH = 150  # same limits as Django's AbstractUser
NAME_MAX_LENGTH = 150

# Matches when a value has at least one non-whitespace character. Used both
# as a field validator and as a database constraint.
HAS_VISIBLE_CHARACTER = r"\S"

validate_not_blank = RegexValidator(
    HAS_VISIBLE_CHARACTER,
    message="Este campo no puede estar vacío ni contener solo espacios.",
    code="blank",
)


class UserRole(models.TextChoices):
    """System role: which screens and data an account can reach."""

    OFFICIAL = "official", "Funcionario"
    ADMINISTRATOR = "administrator", "Administrador"


def _not_blank(field_name: str, message: str) -> models.CheckConstraint:
    """Database-level guarantee that a required text field is not empty or whitespace."""
    return models.CheckConstraint(
        condition=models.Q(**{f"{field_name}__regex": HAS_VISIBLE_CHARACTER}),
        name=f"accounts_user_{field_name}_not_blank",
        violation_error_message=message,
    )


def normalize_institutional_id(value):
    """Trim surrounding whitespace so " UGR-1 " and "UGR-1" are the same ID."""
    return value.strip() if isinstance(value, str) else value


class UserManager(DjangoUserManager):
    def _create_user_object(self, username, email, password, **extra_fields):
        if "institutional_id" in extra_fields:
            extra_fields["institutional_id"] = normalize_institutional_id(extra_fields["institutional_id"])
        return super()._create_user_object(username, email, password, **extra_fields)

    def get_by_natural_key(self, username):
        """Find an account ignoring username case (SPEC-E1, section 5.1).

        Django's ModelBackend authenticates through this method, so login is
        case-insensitive. The case-insensitive unique constraint guarantees
        at most one match.
        """
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": username})

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        """Create a superuser as an administrator.

        It does not receive verdict authorization: can_issue_verdicts keeps
        its default like any other account.
        """
        extra_fields.setdefault("role", UserRole.ADMINISTRATOR)
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    """Individual account of UGR staff.

    The role and the technical authorization are independent (SPEC-E1,
    section 3). can_issue_verdicts is never derived from role, is_staff or
    is_superuser. Decide with accounts.authorization.can_issue_verdicts(),
    never by reading the field directly.

    Usernames are unique regardless of case. Authentication must also ignore
    case when it is implemented (SPEC-E1, section 5.1, task TA6).
    """

    Role = UserRole

    # ASCII only, so no two usernames can look identical while using
    # different alphabets. Personal names below keep full Unicode.
    username_validator = ASCIIUsernameValidator()
    username = models.CharField(
        "nombre de usuario",
        max_length=USERNAME_MAX_LENGTH,
        unique=True,
        validators=[username_validator],
        help_text="Letras sin tilde, números y los caracteres @ . + - _",
        error_messages={"unique": "Ya existe un usuario con ese nombre de usuario."},
    )

    # Required here, unlike in AbstractUser. Email stays optional during E1.
    first_name = models.CharField(
        "nombres", max_length=NAME_MAX_LENGTH, validators=[validate_not_blank]
    )
    last_name = models.CharField(
        "apellidos", max_length=NAME_MAX_LENGTH, validators=[validate_not_blank]
    )

    institutional_id = models.CharField(
        "ID institucional",
        max_length=INSTITUTIONAL_ID_MAX_LENGTH,
        unique=True,
        validators=[validate_not_blank],
        help_text="Identificador de la persona en la UGR. No sirve para iniciar sesión.",
    )
    role = models.CharField(
        "rol",
        max_length=ROLE_MAX_LENGTH,
        choices=UserRole.choices,
        default=UserRole.OFFICIAL,
    )
    can_issue_verdicts = models.BooleanField(
        "habilitación para emitir dictámenes",
        default=False,
        help_text="Habilitación técnica, independiente del rol y de los permisos administrativos.",
    )
    must_change_password = models.BooleanField(
        "debe cambiar la contraseña",
        default=True,
        help_text="La contraseña fue asignada por otra persona y es temporal.",
    )

    objects = UserManager()

    def clean(self) -> None:
        super().clean()
        self.institutional_id = normalize_institutional_id(self.institutional_id)

    REQUIRED_FIELDS = [
        *AbstractUser.REQUIRED_FIELDS,
        "institutional_id",
        "first_name",
        "last_name",
    ]

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(
                Lower("username"),
                name="accounts_user_username_case_insensitive_unique",
                violation_error_message="Ya existe un usuario con ese nombre de usuario.",
            ),
            _not_blank("institutional_id", "El ID institucional es obligatorio."),
            _not_blank("first_name", "Los nombres son obligatorios."),
            _not_blank("last_name", "Los apellidos son obligatorios."),
            models.CheckConstraint(
                condition=models.Q(role__in=UserRole.values),
                name="accounts_user_role_valid",
                violation_error_message="El rol no es válido.",
            ),
        ]


class LoginThrottle(models.Model):
    """Recent failed logins of one (username fingerprint, IP address) pair (SPEC-E1, section 5.3).

    Managed only by accounts.login_throttling. Holds at most FAILURE_LIMIT
    timestamps and no username, password or request data.
    """

    username_digest = models.CharField("huella del nombre de usuario", max_length=64)
    ip_address = models.GenericIPAddressField("dirección IP", null=True, blank=True)
    failures = ArrayField(
        models.DateTimeField(), verbose_name="fallos recientes", default=list, blank=True
    )
    updated_at = models.DateTimeField("última actualización")

    class Meta:
        verbose_name = "control de intentos de acceso"
        verbose_name_plural = "controles de intentos de acceso"
        constraints = [
            models.UniqueConstraint(
                fields=["username_digest", "ip_address"],
                name="accounts_loginthrottle_pair_unique",
                nulls_distinct=False,
            ),
        ]
        indexes = [models.Index(fields=["updated_at"], name="accounts_throttle_updated_idx")]
