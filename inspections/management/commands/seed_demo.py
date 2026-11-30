"""Fictional demonstration data (SPEC-E4, RE4-02 and section 7; E4-TA2; RN-13).

    manage.py seed_demo

Creates four demo accounts and fictional inspections with synthetic photos,
always through the domain services, so the same rules, audit events and
private storage apply as in the application. Enabled only by the
development settings with HABITA_DEMO_DATA_ENABLED=true; the password of
the accounts comes from HABITA_DEMO_PASSWORD and is never printed.

It refuses to run if any non-demo account exists (demo and real data are
never mixed). Before writing anything it checks the evidence root and the
consultant permission. If the demo accounts already exist it reports whether
the data is complete; it never completes or deletes incomplete data.

Partial failures: the accounts commit before the inspections, and each
evidence addition owns its transaction, so a failure half way leaves
incomplete demo data. The command then fails saying so; recovering means
restoring the backup taken before running it, or recreating the development
database, both destructive operations that need explicit approval.
"""

import datetime
import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw

from accounts.authorization import MANAGEMENT_COMMAND_CHANNEL, grant_verdict_authorization, revoke_verdict_authorization
from audit.models import AuditAction
from audit.services import record_event
from inspections import evidence_storage, services
from inspections.access import CONSULT_PERMISSION_APP, CONSULT_PERMISSION_CODENAME
from inspections.models import Inspection, InspectionEvidence
from inspections.evidence_services import add_evidence
from inspections.evidence_upload import ReceivedFile
from inspections.services import FindingData

DEMO_PREFIX = "demo."
DEMO_MARK = "[DEMO]"
PHOTO_SIZE = (640, 480)
# What a complete seed creates; used to tell complete from incomplete demo data.
EXPECTED_INSPECTIONS = 6  # three submitted and three drafts
EXPECTED_EVIDENCE = 6
INCOMPLETE = (
    "Los datos de demostración están incompletos: la orden no los completa ni los borra. Para recuperarse, restaura la "
    "copia previa o recrea la base de desarrollo (operaciones destructivas que requieren aprobación)."
)


@dataclass(frozen=True)
class DemoAccount:
    username: str
    first_name: str
    last_name: str
    institutional_id: str
    administrator: bool = False
    superuser: bool = False


ACCOUNTS = (
    DemoAccount("demo.inspectora", "Ana", "Demo", "DEMO-0001"),
    DemoAccount("demo.inspector", "Luis", "Demo", "DEMO-0002"),
    DemoAccount("demo.consultora", "Marta", "Demo", "DEMO-0003", administrator=True),
    DemoAccount("demo.plataforma", "Operador", "Demo", "DEMO-0004", administrator=True, superuser=True),
)

WALL = {
    "element_type": "wall",
    "condition": "damaged",
    "location": "Muro de fachada, primer piso",
    "severity": "moderate",
    "description": "Grietas diagonales visibles en el muro de fachada (dato ficticio).",
    "findings": [FindingData("wall.crack.diagonal")],
}
COLUMN = {
    "element_type": "column",
    "condition": "damaged",
    "location": "Columna de esquina, primer piso",
    "severity": "severe",
    "description": "Concreto triturado y refuerzo expuesto (dato ficticio).",
    "findings": [FindingData("column.damage.crushed_concrete"), FindingData("column.damage.exposed_reinforcement")],
}
SLAB = {
    "element_type": "slab",
    "condition": "no_damage_observed",
    "location": "Losa del segundo piso",
    "description": "Se revisó la cara inferior sin fisuras visibles (dato ficticio).",
}


class Command(BaseCommand):
    help = "Crea cuentas e inspecciones ficticias, marcadas [DEMO], solo en desarrollo (SPEC-E4, sección 7)."

    def handle(self, *args, **options) -> None:
        password = self._checked_password()
        users = get_user_model().objects
        if users.filter(username__startswith=DEMO_PREFIX).exists():
            if not self._complete():
                raise CommandError(INCOMPLETE)
            self.stdout.write("Los datos de demostración ya existen y están completos; no se cambió nada.")
            return
        if users.exists():
            raise CommandError("La base tiene cuentas que no son de demostración: no se mezclan datos reales y ficticios (RN-13).")
        self._preflight()
        try:
            self._seed(password)
        except Exception as error:
            raise CommandError(f"{INCOMPLETE} Causa: {type(error).__name__}.") from error
        self.stdout.write(
            "Datos de demostración creados y completos: cuentas " + ", ".join(account.username for account in ACCOUNTS)
            + ". La contraseña es la de HABITA_DEMO_PASSWORD."
        )

    def _preflight(self) -> None:
        """Everything a seed needs, checked before any write."""
        problems = evidence_storage.root_problems()
        if problems:
            raise CommandError("La raíz de evidencias no está lista: " + " ".join(problem.message for problem in problems))
        if not Permission.objects.filter(content_type__app_label=CONSULT_PERMISSION_APP, codename=CONSULT_PERMISSION_CODENAME).exists():
            raise CommandError("Falta el permiso de consulta administrativa: aplica las migraciones antes.")

    def _complete(self) -> bool:
        demo = get_user_model().objects.filter(username__startswith=DEMO_PREFIX)
        inspections = Inspection.objects.filter(author__in=demo)
        return (
            set(demo.values_list("username", flat=True)) == {account.username for account in ACCOUNTS}
            and inspections.count() == EXPECTED_INSPECTIONS
            and InspectionEvidence.objects.filter(element__inspection__in=inspections).count() == EXPECTED_EVIDENCE
        )

    def _seed(self, password: str) -> None:
        with transaction.atomic():
            accounts = {account.username: self._create_account(account, password) for account in ACCOUNTS}
        operator, consultant = accounts["demo.plataforma"], accounts["demo.consultora"]
        self._grant_consultation(consultant, operator)
        inspector, revoked = accounts["demo.inspectora"], accounts["demo.inspector"]
        for account in (inspector, revoked):
            grant_verdict_authorization(account, granted_by=operator, channel=MANAGEMENT_COMMAND_CHANNEL)

        with tempfile.TemporaryDirectory() as uploads:
            self._inspections(inspector, revoked, Path(uploads))
        revoke_verdict_authorization(revoked, revoked_by=operator, channel=MANAGEMENT_COMMAND_CHANNEL)

    def _checked_password(self) -> str:
        if not settings.DEMO_DATA_ENABLED:
            raise CommandError("Los datos de demostración solo se crean en desarrollo con HABITA_DEMO_DATA_ENABLED=true.")
        password = settings.DEMO_PASSWORD
        if not password:
            raise CommandError("Define HABITA_DEMO_PASSWORD con la contraseña de las cuentas de demostración.")
        try:
            validate_password(password)
        except ValidationError as error:
            raise CommandError("HABITA_DEMO_PASSWORD no cumple la política de contraseñas: " + " ".join(error.messages)) from None
        return password

    def _create_account(self, account: DemoAccount, password: str):
        User = get_user_model()
        fields = {
            "first_name": account.first_name,
            "last_name": account.last_name,
            "institutional_id": account.institutional_id,
            "must_change_password": False,
        }
        if account.superuser:
            return User.objects.create_superuser(account.username, password=password, **fields)
        if account.administrator:
            fields.update(role=User.Role.ADMINISTRATOR, is_staff=True)
        return User.objects.create_user(account.username, password=password, **fields)

    def _grant_consultation(self, consultant, operator) -> None:
        """The direct consultant permission, audited as the admin would (SPEC-E3, section 11.2)."""
        permission = Permission.objects.get(content_type__app_label=CONSULT_PERMISSION_APP, codename=CONSULT_PERMISSION_CODENAME)
        with transaction.atomic():
            consultant.user_permissions.add(permission)
            record_event(
                AuditAction.USER_PRIVILEGES_CHANGED,
                actor=operator,
                target=consultant,
                metadata={"permissions_granted": f"{CONSULT_PERMISSION_APP}.{CONSULT_PERMISSION_CODENAME}"},
            )

    def _inspections(self, inspector, revoked, uploads: Path) -> None:
        today = timezone.localdate()
        verdicts = (
            ("habitable", "Calle 5 # 10-20", "San Fernando", 19, [SLAB]),
            ("habitable_at_risk", "Carrera 24 # 3-45", "El Peñón", 3, [WALL, SLAB]),
            ("not_habitable", "Avenida 6N # 28-10", "Granada", 2, [COLUMN, WALL]),
        )
        for days, (verdict, address, neighborhood, commune, elements) in enumerate(verdicts, start=3):
            inspection = self._draft(inspector, address, neighborhood, commune, today - datetime.timedelta(days=days))
            self._elements_with_photos(inspector, inspection, elements, uploads)
            services.complete_elements_step(inspector, inspection.pk)
            services.complete_evidence_step(inspector, inspection.pk)
            services.save_insurance_step(inspector, inspection.pk, status="unknown")
            services.save_verdict_step(
                inspector,
                inspection.pk,
                verdict=verdict,
                observations="Observaciones de demostración: ningún dato es real.",
                recommendations="Recomendaciones de demostración.",
                no_damage_justification="Se revisaron los elementos accesibles (dato ficticio).",
            )
            services.submit_inspection(inspector, inspection.pk, confirmed=True)

        at_elements = self._draft(inspector, "Calle 13 # 45-12", "Alameda", 9, today - datetime.timedelta(days=1))
        self._elements_with_photos(inspector, at_elements, [WALL], uploads)
        services.complete_elements_step(inspector, at_elements.pk)
        self._draft(inspector, "Calle 70 # 1-50", "Floralia", 6, today)
        self._draft(revoked, "Carrera 50 # 9-80", "Departamental", 10, today - datetime.timedelta(days=2))

    def _draft(self, inspector, address: str, neighborhood: str, commune: int, date: datetime.date):
        return services.create_inspection(
            inspector,
            address=f"{DEMO_MARK} {address}",
            neighborhood=neighborhood,
            commune=commune,
            housing_type="house",
            floors=2,
            inspection_date=date,
        )

    def _elements_with_photos(self, inspector, inspection, elements: list[dict], uploads: Path) -> None:
        for number, data in enumerate(elements, start=1):
            element = services.add_element(inspector, inspection.pk, **data)
            add_evidence(inspector, inspection.pk, element.pk, self._photo(uploads, f"{inspection.code}-{number}"))

    def _photo(self, uploads: Path, label: str) -> ReceivedFile:
        """A synthetic PNG, never a real photo: a colored canvas labeled DEMO."""
        digest = hashlib.sha256(label.encode()).digest()
        image = Image.new("RGB", PHOTO_SIZE, (60 + digest[0] % 120, 70 + digest[1] % 120, 80 + digest[2] % 120))
        drawing = ImageDraw.Draw(image)
        drawing.rectangle((40, 40, PHOTO_SIZE[0] - 40, PHOTO_SIZE[1] - 40), outline=(255, 255, 255), width=6)
        drawing.text((70, 70), f"DEMO · {label}", fill=(255, 255, 255))
        path = uploads / f"{label}.png"
        image.save(path, "PNG")
        content = path.read_bytes()
        return ReceivedFile("files", f"demo-{label}.png", "image/png", path, len(content), hashlib.sha256(content).hexdigest())
