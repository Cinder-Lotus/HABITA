"""Inspection pages and fragments (SPEC-E2, sections 8 to 12; E2-TA8 to E2-TA11).

Views parse the request, call the domain services and render. Every rule
lives in inspections.services and every access check in inspections.access;
a ValidationError from a service is shown on the form, with what the user
typed kept in place.
"""

from dataclasses import asdict

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.authorization import can_issue_verdicts
from inspections import catalog, consultation, evidence_services, services
from inspections.access import inspection_reader, inspection_writer, inspector_required, readable_inspections
from inspections.catalog import Severity
from inspections.evidence_services import EVIDENCE_PER_ELEMENT_MAX, display_name
from inspections.evidence_upload import evidence_upload, received_upload
from inspections.forms import (
    ConfirmationForm,
    ElementForm,
    ElementRemovalForm,
    EvidenceDescriptionForm,
    EvidenceUploadForm,
    HousingStepForm,
    InsuranceForm,
    VerdictForm,
)
from inspections.models import (
    FORM_VERSIONS,
    LAST_FORM_STEP,
    ElementCondition,
    EvidenceKind,
    Inspection,
    InspectionEvidence,
    InspectionStatus,
    InsuranceInfo,
    InsuranceStatus,
    Verdict,
)
from properties.choices import HousingType
from properties.services import HousingSnapshot, housing_snapshot

# The six steps of form 2026.2 (SPEC-E3, section 8.1).
STEP_TITLES = (
    (1, "Vivienda"), (2, "Elementos"), (3, "Evidencias"), (4, "Seguro"), (5, "Habitabilidad"), (6, "Revisión")
)
STEP_URL_NAMES = {
    1: "inspections:housing",
    2: "inspections:elements",
    3: "inspections:evidence",
    4: "inspections:insurance",
    5: "inspections:verdict",
    6: "inspections:review",
}
# Step pages are shown with GET and saved with POST; any other method is refused (405).
require_step_methods = require_http_methods(["GET", "HEAD", "POST"])

# Step where each submission problem (validate_submission keys) is corrected.
PROBLEM_STEPS = {
    "inspection_date": 1,
    "housing": 1,
    "elements": 2,
    "evidence": 3,
    "evidence_files": 3,
    "insurance": 4,
    "verdict": 5,
    "observations": 5,
    "recommendations": 5,
    "no_damage_justification": 5,
}


# --- Drafts, resumption and read-only view ----------------------------------------------


@require_safe
def drafts(request):
    """ "Mis borradores": the own set filtered to drafts, most recently changed first (SPEC-E3, section 13.2)."""
    own_drafts = (
        consultation.own_inspections(request.user)
        .filter(status=InspectionStatus.DRAFT)
        .select_related("housing")
        .order_by(*consultation.OWN_ORDER)
    )
    rows = [{"inspection": inspection, "address": housing_snapshot(inspection.housing).address} for inspection in own_drafts]
    return render(
        request,
        "inspections/drafts.html",
        {"rows": rows, "can_write": can_issue_verdicts(request.user), "total_steps": LAST_FORM_STEP},
    )


@require_safe
@inspection_writer
def resume(request, inspection):
    """Open a draft at its first pending step (section 8)."""
    return redirect(_step_url(inspection, min(inspection.last_completed_step + 1, LAST_FORM_STEP)))


@require_safe
@inspection_reader
def detail(request, inspection):
    """Read-only view: a submitted inspection, or a draft its author can no longer edit."""
    return render(
        request,
        "inspections/detail.html",
        {
            "inspection": inspection,
            "without_evidence_step": _without_evidence_step(inspection),
            **_summary_context(inspection),
            "can_write": inspection.status == InspectionStatus.DRAFT and can_issue_verdicts(request.user),
        },
    )


# --- Step 1 -------------------------------------------------------------------------------


@require_step_methods
@inspector_required
def create(request):
    """Step 1 without a draft: the first valid save creates it (post/redirect/get, no double creation on reload)."""
    form = HousingStepForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            inspection = services.create_inspection(request.user, **form.cleaned_data, request=request)
        except ValidationError as error:
            form.add_service_errors(error)
        else:
            messages.success(request, f"Borrador {inspection.code} creado. Paso 1 guardado.")
            return redirect(_step_url(inspection, 2))
    return _render_housing_step(request, None, form, reverse("inspections:create"))


@require_step_methods
@inspection_writer
def housing(request, inspection):
    initial = {**asdict(housing_snapshot(inspection.housing)), "inspection_date": inspection.inspection_date}
    form, submitted = _step_form(request, HousingStepForm, initial=initial)
    if submitted and _save(form, services.save_housing_step, request.user, inspection.pk, **form.cleaned_data):
        messages.success(request, "Paso 1 guardado.")
        return redirect(_step_url(inspection, 2))
    return _render_housing_step(request, inspection, form, reverse("inspections:housing", args=[inspection.pk]))


def _render_housing_step(request, inspection: Inspection | None, form, action: str):
    """Step 1, as a page or, for an HTMX submission with errors, as the form fragment."""
    if _is_htmx(request):
        return render(request, "inspections/_housing_form.html", {"form": form, "action": action})
    return _render_step(request, inspection, 1, "inspections/step_housing.html", form=form, action=action)


# --- Step 2: elements and findings ------------------------------------------------------------


@require_step_methods
@inspection_writer
def elements(request, inspection):
    """Step 2. Elements are saved one by one; posting this page only records that the step is done."""
    if request.method == "POST":
        services.complete_elements_step(request.user, inspection.pk)
        messages.success(request, "Paso 2 guardado.")
        return redirect(_step_url(inspection, 3))
    return _render_step(
        request, inspection, 2, "inspections/step_elements.html", **_elements_context(inspection)
    )


@require_step_methods
@inspection_writer
def element_add(request, inspection):
    return _element_form(request, inspection, element=None)


@require_step_methods
@inspection_writer
def element_edit(request, inspection, element_id):
    return _element_form(request, inspection, element=inspection.elements.get(pk=element_id))


@require_POST
@inspection_writer
def element_remove(request, inspection, element_id):
    """Remove an element. One with evidence needs the current number confirmed (SPEC-E3, section 9.5):
    the service decides under the lock, and a refusal shows the confirmation again, never an error page."""
    element = inspection.elements.get(pk=element_id)
    confirmation = ElementRemovalForm(request.POST).confirmed_count()
    try:
        services.remove_element(
            request.user, inspection.pk, element.pk, confirm_evidence_removal=confirmation, request=request
        )
    except ValidationError as error:
        message = " ".join(error.messages)
        if _is_htmx(request):
            return _render_element_list(request, inspection, alert=message)
        return _render_step(
            request,
            inspection,
            2,
            "inspections/element_remove_confirm.html",
            element=element,
            type_label=_type_label(inspection, element),
            evidence_count=element.evidence.count(),
            message=message,
        )
    if _is_htmx(request):
        return _render_element_list(request, inspection)
    messages.success(request, "Elemento quitado.")
    return redirect("inspections:elements", inspection.pk)


def _render_element_list(request, inspection: Inspection, *, alert: str = ""):
    return render(
        request,
        "inspections/_element_list.html",
        {"inspection": inspection, "editable": True, "alert": alert, **_elements_context(inspection)},
    )


def _element_form(request, inspection: Inspection, element):
    """Add or edit an element. A post with "refresh" only redraws the form for the chosen type and condition."""
    action = (
        reverse("inspections:element_edit", args=[inspection.pk, element.pk])
        if element
        else reverse("inspections:element_add", args=[inspection.pk])
    )
    initial = ElementForm.initial_for(element) if element else {}
    locked_type = element.element_type if element and element.evidence.exists() else None
    form, submitted = _step_form(
        request, ElementForm, initial=initial, catalog_version=inspection.catalog_version, locked_type=locked_type
    )
    if submitted:
        if element:
            saved = _save(form, services.update_element, request.user, inspection.pk, element.pk, **form.element_data())
        else:
            saved = _save(form, services.add_element, request.user, inspection.pk, **form.element_data())
        if saved:
            messages.success(request, "Elemento guardado.")
            return redirect("inspections:elements", inspection.pk)
    form.enable_refresh(action)
    context = {"form": form, "action": action, "element": element}
    if _is_htmx(request):
        return render(request, "inspections/_element_form.html", {"inspection": inspection, **context})
    return _render_step(request, inspection, 2, "inspections/element_form.html", **context)


def _elements_context(inspection: Inspection) -> dict:
    rows = _element_rows(inspection)
    evaluated = {row["element_type"] for row in rows}
    return {
        "element_rows": rows,
        "not_evaluated": [
            item.label for item in catalog.get_catalog(inspection.catalog_version).element_types if item.code not in evaluated
        ],
    }


def _element_rows(inspection: Inspection) -> list[dict]:
    """Elements with labels resolved through the inspection's own catalog version (section 5.5)."""
    version = inspection.catalog_version
    rows = []
    for element in inspection.elements.prefetch_related("findings", "evidence"):
        type_label = _type_label(inspection, element)
        rows.append(
            {
                "element": element,
                "element_type": element.element_type,
                "type_label": type_label,
                "evidence_items": _evidence_items(element, type_label),
                "damaged": element.condition == ElementCondition.DAMAGED,
                "condition_label": ElementCondition(element.condition).label,
                "severity_label": Severity(element.severity).label if element.severity else "",
                "findings": [
                    {"label": catalog.label_for(version, finding.code), "detail": finding.detail}
                    for finding in element.findings.all()
                ],
            }
        )
    return rows


# --- Step 3: evidence -----------------------------------------------------------------------


@require_step_methods
@inspection_writer
def evidence(request, inspection):
    """Step 3. Posting this page confirms the step, with or without evidence (SPEC-E3, section 8.3)."""
    if request.method == "POST":
        try:
            services.complete_evidence_step(request.user, inspection.pk)
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
            return redirect(_step_url(inspection, 2))
        messages.success(request, _stored_evidence_message(inspection))
        return redirect(_step_url(inspection, 4))
    return _render_evidence_step(request, inspection)


@require_POST
@inspection_writer
@evidence_upload  # authorization first: an unauthorized request never gets its files received
def evidence_add(request, inspection, element_id):
    """Upload to one element: one message for a refused request, otherwise one result per file (section 9.1)."""
    element = inspection.elements.get(pk=element_id)
    received = received_upload(request)
    if received.rejection:
        outcome = {"message": received.message}
    elif not received.files:
        outcome = {"message": "Elige al menos un archivo."}
    else:
        results = evidence_services.add_evidence_files(request.user, inspection.pk, element.pk, received.files, request=request)
        saved = [result for result in results if result.saved]
        outcome = {
            "results": results,
            "saved": saved,
            "rejected": [result for result in results if not result.saved],
            "summary": f"Se guardaron {len(saved)} de {len(results)} archivos.",
        }
    return _evidence_response(request, inspection, element.pk, outcome=outcome)


@require_POST
@inspection_writer
def evidence_describe(request, inspection, evidence_id):
    evidence = get_object_or_404(InspectionEvidence, pk=evidence_id, element__inspection=inspection)
    form = EvidenceDescriptionForm(request.POST, auto_id=f"id_%s_{evidence.pk}")
    if form.is_valid() and _save(
        form,
        evidence_services.update_evidence_description,
        request.user,
        inspection.pk,
        evidence.pk,
        description=form.cleaned_data["description"],
    ):
        if not _is_htmx(request):
            messages.success(request, "Descripción guardada.")
            return redirect(_step_url(inspection, 3))
        return _evidence_response(request, inspection, evidence.element_id, notice="Descripción guardada.")
    return _evidence_response(request, inspection, evidence.element_id, description_forms={evidence.pk: form})


@require_POST
@inspection_writer
def evidence_remove(request, inspection, evidence_id):
    """Remove one evidence item. Without the confirmation field (no JavaScript), a confirmation page asks first."""
    evidence = get_object_or_404(InspectionEvidence, pk=evidence_id, element__inspection=inspection)
    if request.POST.get("confirmed") != "1":
        if _is_htmx(request):
            return _evidence_response(request, inspection, evidence.element_id, alert="No se quitó: falta la confirmación.")
        return _render_step(
            request,
            inspection,
            3,
            "inspections/evidence_remove_confirm.html",
            evidence=evidence,
            name=display_name(evidence.original_name),
        )
    evidence_services.remove_evidence(request.user, inspection.pk, evidence.pk, request=request)
    if _is_htmx(request):
        return _evidence_response(request, inspection, evidence.element_id, notice="Evidencia quitada.")
    messages.success(request, "Evidencia quitada.")
    return redirect(_step_url(inspection, 3))


def _stored_evidence_message(inspection: Inspection) -> str:
    """The server's account of what step 3 holds, read from the database when continuing (TA9)."""
    stored = InspectionEvidence.objects.filter(element__inspection=inspection)
    photos = stored.filter(kind=EvidenceKind.PHOTO).count()
    videos = stored.filter(kind=EvidenceKind.VIDEO).count()
    photo_text = f"{photos} foto" if photos == 1 else f"{photos} fotos"
    video_text = f"{videos} video" if videos == 1 else f"{videos} videos"
    return f"Paso 3 confirmado: {photo_text} y {video_text} guardados."


def _render_evidence_step(request, inspection: Inspection, **section_options):
    return _render_step(
        request, inspection, 3, "inspections/step_evidence.html", sections=_evidence_sections(inspection, **section_options)
    )


def _evidence_response(request, inspection: Inspection, element_id: int, **section_options):
    """HTMX gets the element's section only; a plain form gets the whole step page."""
    if not _is_htmx(request):
        return _render_evidence_step(request, inspection, element_id=element_id, **section_options)
    sections = _evidence_sections(inspection, element_id=element_id, **section_options)
    section = next(section for section in sections if section["element"].pk == element_id)
    return render(
        request, "inspections/_evidence_element.html", {"inspection": inspection, "section": section, "editable": True}
    )


def _evidence_sections(
    inspection: Inspection,
    *,
    element_id: int | None = None,
    outcome: dict | None = None,
    notice: str = "",
    alert: str = "",
    description_forms: dict | None = None,
) -> list[dict]:
    """One section per element, with its saved evidence; messages go to the section of element_id."""
    description_forms = description_forms or {}
    sections = []
    for element in inspection.elements.prefetch_related("evidence"):
        type_label = _type_label(inspection, element)
        targeted = element.pk == element_id
        sections.append(
            {
                "element": element,
                "type_label": type_label,
                "items": _evidence_items(element, type_label, description_forms),
                "upload_form": EvidenceUploadForm(auto_id=f"id_%s_{element.pk}"),
                "limit": EVIDENCE_PER_ELEMENT_MAX,
                "outcome": outcome if targeted else None,
                "notice": notice if targeted else "",
                "alert": alert if targeted else "",
            }
        )
    return sections


def _evidence_items(element, type_label: str, description_forms: dict | None = None) -> list[dict]:
    """Saved evidence with its alternative text: the description, or "Foto n de ..." (section 9.3).

    With description_forms (step 3) each item also carries its description form.
    """
    numbers = {EvidenceKind.PHOTO: 0, EvidenceKind.VIDEO: 0}
    items = []
    for evidence in element.evidence.all():
        numbers[evidence.kind] += 1
        default_text = f"{EvidenceKind(evidence.kind).label} {numbers[evidence.kind]} de {type_label} · {element.location}"
        form = None
        if description_forms is not None:
            form = description_forms.get(evidence.pk) or EvidenceDescriptionForm(
                initial={"description": evidence.description}, auto_id=f"id_%s_{evidence.pk}"
            )
        items.append(
            {
                "evidence": evidence,
                "is_video": evidence.kind == EvidenceKind.VIDEO,
                "name": display_name(evidence.original_name),
                "alt": evidence.description or default_text,
                "form": form,
            }
        )
    return items


def _type_label(inspection: Inspection, element) -> str:
    element_type = catalog.get_catalog(inspection.catalog_version).element_type(element.element_type)
    return element_type.label if element_type else element.element_type


# --- Steps 4 and 5: insurance and habitability ---------------------------------------------


@require_step_methods
@inspection_writer
def insurance(request, inspection):
    action = reverse("inspections:insurance", args=[inspection.pk])
    saved = InsuranceInfo.objects.filter(inspection=inspection).first()
    initial = {"status": saved.status, "insurer": saved.insurer, "notes": saved.notes} if saved else {}
    form, submitted = _step_form(request, InsuranceForm, initial=initial)
    if submitted and _save(form, services.save_insurance_step, request.user, inspection.pk, **form.cleaned_data):
        messages.success(request, "Paso 4 guardado.")
        return redirect(_step_url(inspection, 5))
    form.enable_refresh(action)
    if _is_htmx(request):
        return render(request, "inspections/_insurance_form.html", {"inspection": inspection, "form": form, "action": action})
    return _render_step(request, inspection, 4, "inspections/step_insurance.html", form=form, action=action)


@require_step_methods
@inspection_writer
def verdict(request, inspection):
    asks_justification = not inspection.elements.filter(condition=ElementCondition.DAMAGED).exists()
    initial = {
        "verdict": inspection.verdict or "",
        "observations": inspection.observations,
        "recommendations": inspection.recommendations,
        "no_damage_justification": inspection.no_damage_justification,
    }
    form, submitted = _step_form(request, VerdictForm, initial=initial, asks_justification=asks_justification)
    if submitted and _save(form, services.save_verdict_step, request.user, inspection.pk, **form.step_data()):
        messages.success(request, "Paso 5 guardado.")
        return redirect(_step_url(inspection, 6))
    return _render_step(
        request, inspection, 5, "inspections/step_verdict.html", form=form, action=reverse("inspections:verdict", args=[inspection.pk])
    )


# --- Step 6: review and submission ----------------------------------------------------------


@require_step_methods
@inspection_writer
def review(request, inspection):
    """Summary of the stored draft, what is still missing, and submission with explicit confirmation."""
    form = ConfirmationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            submitted_now = services.submit_inspection(
                request.user, inspection.pk, confirmed=form.cleaned_data["confirmed"], request=request
            )
        except ValidationError as error:
            if "confirmed" in error.message_dict:
                form.add_error("confirmed", error.message_dict["confirmed"])
            else:  # the missing parts are listed from validate_submission below
                form.add_error(None, "No se presentó: completa lo que falta.")
        else:
            if submitted_now:
                messages.success(request, "Inspección presentada.")
            else:
                messages.info(request, "Esta inspección ya estaba presentada; no se registró de nuevo.")
            return redirect("inspections:detail", inspection.pk)
    return _render_step(
        request,
        inspection,
        6,
        "inspections/step_review.html",
        form=form,
        action=reverse("inspections:review", args=[inspection.pk]),
        problems=_submission_problems(inspection),
        **_summary_context(inspection),
    )


def _submission_problems(inspection: Inspection) -> list[dict]:
    try:
        services.validate_submission(inspection)
    except ValidationError as error:
        return [
            {
                "message": message,
                "step": PROBLEM_STEPS[key],
                "url": reverse(STEP_URL_NAMES[PROBLEM_STEPS[key]], args=[inspection.pk]),
            }
            for key, key_messages in error.message_dict.items()
            for message in key_messages
        ]
    return []


def _summary_context(inspection: Inspection) -> dict:
    """Everything stored for an inspection, ready to read; labels come from its own catalog version."""
    insurance = InsuranceInfo.objects.filter(inspection=inspection).first()
    return {
        "housing": _displayed_housing(inspection),
        "responsible": inspection.author.get_full_name(),
        **_elements_context(inspection),
        "insurance": insurance,
        "insurance_label": InsuranceStatus(insurance.status).label if insurance else "",
        "verdict_label": Verdict(inspection.verdict).label if inspection.verdict else "",
    }


def _without_evidence_step(inspection: Inspection) -> bool:
    """A submitted inspection whose form version had no evidence step (SPEC-E3, section 8.5)."""
    return inspection.status == InspectionStatus.SUBMITTED and not FORM_VERSIONS[inspection.form_version].has_evidence_step


def _step_form(request, form_class, *, initial: dict, **form_kwargs):
    """The form for this request, and whether it was submitted valid for saving.

    A GET shows the saved values. A POST with "refresh" redraws with what was
    typed, unvalidated, so fields not filled in yet show no errors. Any other
    POST is validated.
    """
    if request.method != "POST":
        return form_class(initial=initial, **form_kwargs), False
    if "refresh" in request.POST:
        return form_class(initial=form_class.typed_values(request.POST), **form_kwargs), False
    form = form_class(request.POST, **form_kwargs)
    return form, form.is_valid()


def _save(form, operation, *args, **kwargs) -> bool:
    """Run a service write; on a ValidationError show it on the form and report failure."""
    try:
        operation(*args, **kwargs)
    except ValidationError as error:
        form.add_service_errors(error)
        return False
    return True


def _is_htmx(request) -> bool:
    return request.headers.get("HX-Request") == "true"


# --- Shared helpers --------------------------------------------------------------------------


def _render_step(request, inspection: Inspection | None, current: int, template: str, **context):
    return render(
        request,
        template,
        {"inspection": inspection, "current_step": current, "steps": _steps(inspection, current), **context},
    )


def _steps(inspection: Inspection | None, current: int) -> list[dict]:
    """The step indicator: completed steps and the next pending one can be opened."""
    completed = inspection.last_completed_step if inspection else 0
    return [
        {
            "number": number,
            "title": title,
            "current": number == current,
            "completed": number <= completed,
            "url": reverse(STEP_URL_NAMES[number], args=[inspection.pk]) if inspection and number <= completed + 1 else None,
        }
        for number, title in STEP_TITLES
    ]


def _step_url(inspection: Inspection, step: int) -> str:
    return reverse(STEP_URL_NAMES[step], args=[inspection.pk])


def _displayed_housing(inspection: Inspection) -> dict:
    """A submitted inspection shows its snapshot, never the current housing (section 6.2)."""
    if inspection.status == InspectionStatus.SUBMITTED:
        data = HousingSnapshot(
            address=inspection.snapshot_address,
            neighborhood=inspection.snapshot_neighborhood,
            commune=inspection.snapshot_commune,
            housing_type=inspection.snapshot_housing_type,
            floors=inspection.snapshot_floors,
        )
    else:
        data = housing_snapshot(inspection.housing)
    return {**asdict(data), "housing_type_label": HousingType(data.housing_type).label}
