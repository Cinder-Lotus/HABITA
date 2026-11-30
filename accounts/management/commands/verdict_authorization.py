"""Demonstration verdict authorization (SPEC-E2, section 9; E2-TA5).

    manage.py verdict_authorization {grant|revoke} <username> --actor <username>

Provisional mechanism for the academic MVP, NOT an institutional
certification: who authorizes inspectors in production is pending
(SPEC-E2, section 17, question 1).

- Disabled unless the development settings enable it with
  HABITA_DEMO_VERDICT_AUTHORIZATION_ENABLED=true; production always disables it.
- Use only on development or demonstration databases, never on one holding
  real institutional data (RN-13). The settings flag is an application-level
  restriction; keeping institutional data out of those databases is an
  operational responsibility of the deployment, not something the flag ensures.
- Trusted local operator: whoever runs it has access to the server and the
  database and *declares* the actor. The attribution is not an identity
  authenticated through the web application.
- The services of accounts.authorization keep every rule (no self-change,
  no grant to an inactive account, row locking, atomic audit) and require
  the declared actor to have admin access, read under the row lock.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.management.base import BaseCommand, CommandError

from accounts.authorization import (
    MANAGEMENT_COMMAND_CHANNEL,
    AuthorizationTargetError,
    grant_verdict_authorization,
    revoke_verdict_authorization,
)

GRANT, REVOKE = "grant", "revoke"
DEMO_NOTICE = "Habilitación técnica de demostración: no es una certificación institucional."


class Command(BaseCommand):
    help = (
        "Concede o retira la habilitación técnica de DEMOSTRACIÓN. Solo en bases de desarrollo "
        "o demostración, con HABITA_DEMO_VERDICT_AUTHORIZATION_ENABLED=true; desactivado en producción."
    )

    def add_arguments(self, parser):
        parser.add_argument("operation", choices=[GRANT, REVOKE])
        parser.add_argument("username", help="Cuenta que recibe o pierde la habilitación.")
        parser.add_argument(
            "--actor",
            required=True,
            help="Cuenta administradora declarada como responsable (activa, staff y rol administrador).",
        )

    def handle(self, *args, operation: str, username: str, actor: str, **options) -> None:
        if not settings.DEMO_VERDICT_AUTHORIZATION_ENABLED:
            raise CommandError(
                "El comando de habilitación de demostración está desactivado. Solo se activa en desarrollo "
                "o demostración con HABITA_DEMO_VERDICT_AUTHORIZATION_ENABLED=true."
            )

        declared_actor = _account(actor, "La cuenta declarada como responsable no existe.")
        target = _account(username, "La cuenta indicada no existe.")
        try:
            if operation == GRANT:
                changed = grant_verdict_authorization(
                    target, granted_by=declared_actor, channel=MANAGEMENT_COMMAND_CHANNEL
                )
            else:
                changed = revoke_verdict_authorization(
                    target, revoked_by=declared_actor, channel=MANAGEMENT_COMMAND_CHANNEL
                )
        except (PermissionDenied, AuthorizationTargetError) as error:
            raise CommandError(str(error)) from error

        verb = "concedida" if operation == GRANT else "retirada"
        result = f"Habilitación {verb} a {target.username}." if changed else "Sin cambios: la habilitación ya estaba así."
        self.stdout.write(f"{result} {DEMO_NOTICE}")


def _account(username: str, missing_message: str):
    try:
        return get_user_model()._default_manager.get_by_natural_key(username)
    except get_user_model().DoesNotExist:
        raise CommandError(missing_message) from None
