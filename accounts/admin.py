"""Account management in the Django admin (SPEC-E1, section 5.4; TA12).

Provisional project policy for the academic MVP (2026-11-27), not an
approved UGR institutional policy:

- Ordinary administrators create, edit, activate, deactivate and reset the
  passwords of ordinary official accounts only. They never create or
  promote administrators, touch other administrators, superusers or
  accounts holding technical authorization, nor grant privileges.
- Superusers also manage ordinary administrator accounts (role, admin
  access and model permissions), but not other superusers.
- Nobody resets the password of a superuser or of an account holding
  technical authorization, resets their own password here (self-service
  form instead), changes their own role or activation, elevates their own
  privileges, creates superusers, edits can_issue_verdicts or deletes
  accounts. The TA5 grant/revoke services are not exposed.

The rules are enforced on the server: permission checks on every request,
fields removed from the forms, and a re-check against locked, persisted
actor and target rows before any change is saved. Every new account and
every reset gets a temporary password, and effective changes are audited
in the same transaction as the change.
"""

from typing import NamedTuple

from django.contrib import admin
from django.contrib.admin.utils import unquote
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q

from audit.models import AuditAction
from audit.services import record_event

from .models import User, UserRole

ALWAYS_READ_ONLY = ("can_issue_verdicts", "must_change_password", "is_superuser", "last_login", "date_joined")
# Fields only a superuser may edit, and never on their own account.
PRIVILEGE_FIELDS = ("role", "is_staff", "user_permissions")
SELF_READ_ONLY = (*PRIVILEGE_FIELDS, "is_active")
# Model permissions an administrator can need in E1: manage accounts and
# consult the audit trail (SPEC-E1, sections 5.4 and 7). Nothing else is
# assignable from the admin.
ASSIGNABLE_PERMISSIONS = (
    "accounts.add_user",
    "accounts.change_user",
    "accounts.view_user",
    "audit.view_auditevent",
    "inspections.view_all_inspections",  # SPEC-E3, section 11.2; a text identifier, accounts never imports inspections
)


def assignable_permissions():
    condition = Q()
    for identifier in ASSIGNABLE_PERMISSIONS:
        app_label, codename = identifier.split(".")
        condition |= Q(content_type__app_label=app_label, codename=codename)
    return Permission.objects.filter(condition).select_related("content_type")


def permission_identifier(permission: Permission) -> str:
    """Stable identifier, independent of database ids: app_label.codename."""
    return f"{permission.content_type.app_label}.{permission.codename}"


# --- Policy ---------------------------------------------------------------


def is_privileged(user: User) -> bool:
    """Any account beyond an ordinary official."""
    return (
        user.is_superuser
        or user.is_staff
        or user.role == UserRole.ADMINISTRATOR
        or user.can_issue_verdicts
    )


def can_change_account(actor: User, target: User) -> bool:
    if target.pk == actor.pk:
        return True  # own account: personal data only (SELF_READ_ONLY)
    if target.is_superuser:
        return False
    if actor.is_superuser:
        return True
    return not is_privileged(target)


def can_reset_password(actor: User, target: User) -> bool:
    if target.pk == actor.pk or target.is_superuser or target.can_issue_verdicts:
        return False
    return can_change_account(actor, target)


def _has_admin_access(user: User) -> bool:
    return user.is_active and user.is_staff and user.role == UserRole.ADMINISTRATOR


def _lock_accounts(*pks) -> dict:
    """Lock the rows in primary-key order (no deadlocks) and return them by pk."""
    rows = User.objects.select_for_update().filter(pk__in=set(pks)).order_by("pk")
    return {user.pk: user for user in rows}


def _locked_actor(request) -> User:
    actor = _lock_accounts(request.user.pk).get(request.user.pk)
    if actor is None or not _has_admin_access(actor):
        raise PermissionDenied
    return actor


def _locked_actor_and_target(request, target_pk) -> tuple[User, User]:
    rows = _lock_accounts(request.user.pk, target_pk)
    actor, target = rows.get(request.user.pk), rows.get(target_pk)
    if actor is None or target is None or not _has_admin_access(actor):
        raise PermissionDenied
    return actor, target


# --- Audit ----------------------------------------------------------------


def role_change_metadata(previous_role: str, new_role: str) -> dict[str, str]:
    """Approved metadata for user_role_changed; both values must be catalog roles."""
    for role in (previous_role, new_role):
        if role not in UserRole.values:
            raise ValueError(f"Unknown role: {role!r}")
    return {"previous_role": previous_role, "new_role": new_role}


class AccountState(NamedTuple):
    """The audited part of an account, read from the database."""

    role: str
    is_active: bool
    is_staff: bool
    permissions: frozenset[str]


def account_state(user: User) -> AccountState:
    permissions = user.user_permissions.select_related("content_type")
    return AccountState(
        role=user.role,
        is_active=user.is_active,
        is_staff=user.is_staff,
        permissions=frozenset(permission_identifier(p) for p in permissions),
    )


def privileges_change_metadata(previous: AccountState, current: AccountState) -> dict:
    """Approved metadata for user_privileges_changed, only for what changed.

    Permission lists are bounded by ASSIGNABLE_PERMISSIONS; the audit model
    rejects (never truncates) a value that would exceed its size limits.
    """
    metadata = {}
    if previous.is_staff != current.is_staff:
        metadata.update(previous_staff=previous.is_staff, new_staff=current.is_staff)
    granted = sorted(current.permissions - previous.permissions)
    revoked = sorted(previous.permissions - current.permissions)
    if granted:
        metadata["permissions_granted"] = ",".join(granted)
    if revoked:
        metadata["permissions_revoked"] = ",".join(revoked)
    return metadata


def account_change_events(
    previous: AccountState | None, current: AccountState
) -> list[tuple[str, dict | None]]:
    """Audit actions and their metadata for an effective change made in the admin."""
    if previous is None:
        return [(AuditAction.USER_CREATED, None)]
    events = []
    if previous.is_active != current.is_active:
        action = AuditAction.USER_ACTIVATED if current.is_active else AuditAction.USER_DEACTIVATED
        events.append((action, None))
    if previous.role != current.role:
        events.append((AuditAction.USER_ROLE_CHANGED, role_change_metadata(previous.role, current.role)))
    privileges = privileges_change_metadata(previous, current)
    if privileges:
        events.append((AuditAction.USER_PRIVILEGES_CHANGED, privileges))
    return events


# --- Forms ----------------------------------------------------------------


class AccountCreationForm(UserCreationForm):
    """New account with a temporary password checked by the password validators."""

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "email", "institutional_id", "role")


class AccountChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User

    def clean(self):
        cleaned_data = super().clean()
        stays_official = (
            self.instance.role != UserRole.ADMINISTRATOR
            and cleaned_data.get("role", self.instance.role) != UserRole.ADMINISTRATOR
        )
        # A demotion removes privileges by itself (save_model); granting them
        # to an account that stays an official is rejected.
        if stays_official and cleaned_data.get("is_staff"):
            self.add_error("is_staff", ValidationError("Solo una cuenta con rol administrador puede acceder al admin."))
        if stays_official and cleaned_data.get("user_permissions"):
            self.add_error(
                "user_permissions",
                ValidationError("Una cuenta de funcionario no puede tener permisos de administración."),
            )
        return cleaned_data


class TemporaryPasswordResetForm(AdminPasswordChangeForm):
    """Administrator reset: always sets a usable, temporary password."""

    def __init__(self, user, *args, **kwargs):
        super().__init__(user, *args, **kwargs)
        self.fields.pop("usable_password", None)
        self.fields["password1"].required = True
        self.fields["password2"].required = True

    def save(self, commit=True):
        self.user.must_change_password = True
        return super().save(commit=commit)


# --- Admin ----------------------------------------------------------------


@admin.register(User)
class AccountAdmin(DjangoUserAdmin):
    form = AccountChangeForm
    add_form = AccountCreationForm
    change_password_form = TemporaryPasswordResetForm

    list_display = ("username", "first_name", "last_name", "institutional_id", "role", "is_active")
    list_filter = ("role", "is_active")
    search_fields = ("username", "first_name", "last_name", "institutional_id")
    ordering = ("username",)
    actions = None
    filter_horizontal = ("user_permissions",)

    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Datos personales", {"fields": ("first_name", "last_name", "email", "institutional_id")}),
        ("Acceso a la plataforma", {"fields": ("role", "is_active")}),
        (
            "Habilitación técnica",
            {
                "fields": ("can_issue_verdicts",),
                "description": "Solo lectura: la política institucional para concederla está pendiente.",
            },
        ),
        ("Estado de la cuenta", {"fields": ("must_change_password", "last_login", "date_joined")}),
        ("Acceso al admin", {"fields": ("is_staff", "is_superuser", "user_permissions")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "username",
                    "first_name",
                    "last_name",
                    "email",
                    "institutional_id",
                    "role",
                    "password1",
                    "password2",
                ),
            },
        ),
    )

    def get_fieldsets(self, request, obj=None):
        if obj is None and not request.user.is_superuser:
            # Ordinary administrators create officials only: no role choice.
            name, options = self.add_fieldsets[0]
            fields = tuple(field for field in options["fields"] if field != "role")
            return ((name, {**options, "fields": fields}),)
        return super().get_fieldsets(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = set(ALWAYS_READ_ONLY)
        if not request.user.is_superuser:
            fields.update(PRIVILEGE_FIELDS)
        if obj is not None and obj.pk == request.user.pk:
            fields.update(SELF_READ_ONLY)
        if obj is None:
            fields.discard("role")  # the add form decides; save_model enforces the rule
        return tuple(fields)

    def has_change_permission(self, request, obj=None):
        if obj is not None and not can_change_account(request.user, obj):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "user_permissions":
            kwargs["queryset"] = assignable_permissions()
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        # changeform_view already runs inside transaction.atomic.
        if not change:
            actor = _locked_actor(request)
            if not actor.is_superuser and obj.role != UserRole.OFFICIAL:
                raise PermissionDenied
            obj.save()
            self._record_changes(request, None, obj)
            return

        actor, target = _locked_actor_and_target(request, obj.pk)
        if not can_change_account(actor, target):
            raise PermissionDenied
        previous = account_state(target)
        # Apply the edit to the locked, current row and write only what the
        # actor may edit and actually changed: concurrent changes to anything
        # else (password, can_issue_verdicts, ...) are preserved.
        changed = self._authorized_changes(form)
        fields = changed & self._concrete_field_names()
        for name in fields:
            setattr(target, name, getattr(obj, name))
        current_permissions = set(target.user_permissions.all())
        permissions = (
            set(form.cleaned_data["user_permissions"]) if "user_permissions" in changed else current_permissions
        )
        if target.role != UserRole.ADMINISTRATOR:
            # Officials hold no admin privileges: a demotion removes them.
            if target.is_staff:
                target.is_staff = False
                fields.add("is_staff")
            permissions = set()
        if fields:
            target.save(update_fields=sorted(fields))
        if permissions != current_permissions:
            target.user_permissions.set(permissions)
        self._record_changes(request, previous, target)
        obj.refresh_from_db()

    def save_related(self, request, form, formsets, change):
        # Permissions are written by save_model under the row lock, and only
        # when they change, so form.save_m2m() is not called here.
        for formset in formsets:
            self.save_formset(request, form, formset, change=change)

    def user_change_password(self, request, id, form_url=""):
        # Django's view is not atomic: the reset and its audit event commit together.
        with transaction.atomic():
            if request.method == "POST":
                target_pk = User._meta.pk.to_python(unquote(id))
                actor, target = _locked_actor_and_target(request, target_pk)
                if not can_reset_password(actor, target):
                    raise PermissionDenied
            else:
                target = self.get_object(request, unquote(id))  # None: Django answers 404
                if target is not None and not can_reset_password(request.user, target):
                    raise PermissionDenied
            response = super().user_change_password(request, id, form_url)
            if request.method == "POST" and response.status_code == 302:  # reset saved
                record_event(
                    AuditAction.PASSWORD_RESET_BY_ADMIN, actor=request.user, target=target, request=request
                )
        return response

    def _record_changes(self, request, previous: AccountState | None, target: User) -> None:
        for action, metadata in account_change_events(previous, account_state(target)):
            record_event(action, actor=request.user, target=target, request=request, metadata=metadata)

    @staticmethod
    def _authorized_changes(form) -> set[str]:
        """Fields present in this actor's form, enabled and changed by the submission."""
        return {
            name
            for name in form.changed_data
            if name in form.fields and not form.fields[name].disabled
        }

    @staticmethod
    def _concrete_field_names() -> set[str]:
        return {field.name for field in User._meta.concrete_fields}
