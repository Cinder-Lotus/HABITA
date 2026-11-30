"""Dashboards and listings (SPEC-E3, section 13; E3-TA13 and TA15).

Each view takes its profile's authorized set from inspections.consultation
and computes listings and counts on that same filtered set. Administrative
views require the consultant predicate before looking anything up (403), and
only ever see submitted inspections.
"""

from functools import wraps

from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_safe

from accounts.authorization import can_issue_verdicts
from audit.models import AuditAction
from audit.services import record_event
from inspections import consultation, views
from inspections.access import is_admin_consultant
from inspections.models import InspectionStatus, Verdict


def consultant_required(view):
    """403 for anyone but an administrative consultant, before any record is looked up (section 11.2)."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not is_admin_consultant(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


# --- The inspector's own records (section 13.1 and 13.2) ----------------------------------------------------


@require_safe
def dashboard(request):
    """The inspector's dashboard: final verdicts, drafts apart and the latest records."""
    own = consultation.own_inspections(request.user)
    recent = own.select_related("housing").order_by(*consultation.OWN_ORDER)[: consultation.RECENT_COUNT]
    return render(
        request,
        "inspections/dashboard.html",
        {
            "counts": consultation.verdict_counts(own),
            "recent": [_row(inspection) for inspection in recent],
            "can_write": can_issue_verdicts(request.user),
        },
    )


@require_safe
def reports(request):
    """ "Mis reportes": own inspections in both states, filtered and paginated."""
    form = consultation.InspectionFilterForm(request.GET)
    queryset = consultation.apply_filters(consultation.own_inspections(request.user), form.filters())
    return _render_listing(
        request,
        "inspections/reports.html",
        form,
        queryset.order_by(*consultation.OWN_ORDER),
        can_write=can_issue_verdicts(request.user),
    )


# --- Administrative consultation (sections 13.4 and 13.5) -----------------------------------------------------


@require_safe
@consultant_required
def admin_dashboard(request):
    submitted = consultation.consultable_submitted(request.user)
    counts = consultation.verdict_counts(submitted)
    counts["drafts"] = None  # foreign drafts are never counted
    recent = submitted.select_related("housing", "author").order_by(*consultation.SUBMITTED_ORDER)
    return render(
        request,
        "inspections/admin_dashboard.html",
        {
            "counts": counts,
            "recent": [_row(inspection) for inspection in recent[: consultation.RECENT_COUNT]],
            "by_official": consultation.officials().filter(submitted_total__gt=0).order_by("-submitted_total", "last_name", "pk"),
        },
    )


@require_safe
@consultant_required
def admin_reports(request):
    form = consultation.ConsultationFilterForm(request.GET, officials=consultation.officials())
    queryset = consultation.apply_filters(consultation.consultable_submitted(request.user), form.filters())
    return _render_listing(
        request, "inspections/admin_reports.html", form, queryset.order_by(*consultation.SUBMITTED_ORDER), show_author=True
    )


@require_safe
@consultant_required
def admin_officials(request):
    return render(request, "inspections/admin_officials.html", {"officials": consultation.officials()})


@require_safe
@consultant_required
def admin_official_reports(request, user_id):
    official = get_object_or_404(consultation.officials(), pk=user_id)
    form = consultation.ConsultationFilterForm(request.GET)
    queryset = consultation.apply_filters(
        consultation.consultable_submitted(request.user).filter(author=official), form.filters()
    )
    return _render_listing(
        request,
        "inspections/admin_official_reports.html",
        form,
        queryset.order_by(*consultation.SUBMITTED_ORDER),
        official=official,
    )


@require_GET  # HEAD would record a consultation without showing anything
@consultant_required
def admin_detail(request, inspection_id):
    """Read-only detail of a submitted inspection. Someone else's is audited first: no event, no page (section 14)."""
    inspection = get_object_or_404(consultation.consultable_submitted(request.user).select_related("author"), pk=inspection_id)
    if inspection.author_id != request.user.pk:
        record_event(AuditAction.INSPECTION_CONSULTED_BY_ADMIN, actor=request.user, target=inspection, request=request)
    return render(
        request,
        "inspections/admin_detail.html",
        {
            "inspection": inspection,
            "without_evidence_step": views._without_evidence_step(inspection),
            **views._summary_context(inspection),
        },
    )


# --- Shared ------------------------------------------------------------------------------------------------------


def _render_listing(request, template: str, form, queryset, **context):
    page = consultation.page_of(queryset, form)
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        template,
        {"form": form, "page": page, "rows": [_row(inspection) for inspection in page], "query": query.urlencode(), **context},
    )


def _row(inspection) -> dict:
    """What a listing shows: a submitted inspection's snapshot, a draft's current housing (section 6.2)."""
    submitted = inspection.status == InspectionStatus.SUBMITTED
    return {
        "inspection": inspection,
        "submitted": submitted,
        "address": inspection.snapshot_address if submitted else inspection.housing.address,
        "neighborhood": inspection.snapshot_neighborhood if submitted else inspection.housing.neighborhood,
        "status_label": InspectionStatus(inspection.status).label,
        "verdict_label": Verdict(inspection.verdict).label if submitted else "",
    }
