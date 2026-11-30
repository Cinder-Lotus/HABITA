"""Navigation entries and home actions of the inspections app (SPEC-E2, section 8; SPEC-E3, section 13; SPEC-E4, RE4-01).

The shell shows app_navigation; the home page also shows each entry's
description and app_actions, so core never references this app.
"""

from django.urls import reverse

from accounts.authorization import can_issue_verdicts
from inspections.access import is_admin_consultant, readable_inspections


def navigation(request) -> dict:
    """Own entries for authorized inspectors and authors with records (read-only after a revocation);
    "Consulta" for administrative consultants (SPEC-E3, section 13)."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    authorized = can_issue_verdicts(user)
    entries = []
    if authorized or readable_inspections(user).exists():
        entries += [
            ("Tablero", "inspections:dashboard", "Tus presentadas por veredicto, tus borradores y lo más reciente."),
            ("Mis reportes", "inspections:reports", "Todas tus inspecciones, con filtros."),
            ("Inspecciones", "inspections:drafts", "Tus borradores, para continuarlos donde los dejaste."),
        ]
    if is_admin_consultant(user):
        entries.append(
            ("Consulta", "inspections:admin_dashboard", "Inspecciones presentadas de todos los funcionarios, en solo lectura.")
        )
    if not entries:
        return {}
    match = request.resolver_match
    current = match.view_name if match is not None else ""
    actions = [{"label": "Nueva inspección", "url": reverse("inspections:create")}] if authorized else []
    return {
        "app_navigation": [
            {
                "label": label,
                "url": reverse(name),
                "description": description,
                "active": current == name or (name == "inspections:drafts" and _in_drafts(current)),
            }
            for label, name, description in entries
        ],
        "app_actions": actions,
    }


def _in_drafts(view_name: str) -> bool:
    """The draft pages (steps, detail) keep "Inspecciones" highlighted, as in E2."""
    return view_name.startswith("inspections:") and not (
        view_name in {"inspections:dashboard", "inspections:reports"} or view_name.startswith("inspections:admin_")
    )
