"""Authorized sets, filters and counts for dashboards and listings (SPEC-E3, sections 11.2 and 13; E3-TA13 to TA15).

One authorized set per profile: dashboards, listings and their counts are
computed on that same filtered set, so no count can include a record its
listing would hide. Listings never load evidence or files.
"""

from django import forms
from django.contrib.auth import get_user_model
from django.core.paginator import EmptyPage, Page, Paginator
from django.db.models import Count, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce

from inspections.access import is_admin_consultant, readable_inspections
from inspections.models import Inspection, InspectionStatus, Verdict
from properties.services import housing_text_filter

OWN_ORDER = ("-updated_at", "-pk")  # last activity: submission or change (section 13.2)
SUBMITTED_ORDER = ("-submitted_at", "-pk")  # global consultation (section 13.4)
PAGE_SIZE = 20
RECENT_COUNT = 5
SEARCH_MAX_LENGTH = 200
MISSING_PAGE = "La página no existe."


def own_inspections(user) -> QuerySet[Inspection]:
    """The user's own inspections, drafts and submitted ones."""
    return readable_inspections(user)


def consultable_submitted(user) -> QuerySet[Inspection]:
    """Every submitted inspection, only for an administrative consultant (section 11.2); never a draft."""
    if not is_admin_consultant(user):
        return Inspection.objects.none()
    return Inspection.objects.filter(status=InspectionStatus.SUBMITTED)


def officials() -> QuerySet:
    """Accounts with the official role or with submitted inspections, with their submitted count (section 13.5)."""
    submitted = Inspection.objects.filter(status=InspectionStatus.SUBMITTED)
    per_author = (
        submitted.filter(author=OuterRef("pk")).order_by().values("author").annotate(total=Count("pk")).values("total")
    )
    accounts = get_user_model().objects
    return (
        accounts.filter(Q(role=accounts.model.Role.OFFICIAL) | Q(pk__in=submitted.values("author")))
        .annotate(submitted_total=Coalesce(Subquery(per_author), 0))
        .order_by("last_name", "first_name", "pk")
    )


class InspectionFilterForm(forms.Form):
    """Filters of section 13.2; the global consultation (section 13.4) adds the official and drops the state."""

    q = forms.CharField(label="Buscar", required=False, max_length=SEARCH_MAX_LENGTH, help_text="Código, dirección o barrio.")
    date_from = forms.DateField(
        label="Inspeccionada desde", required=False, widget=forms.DateInput(attrs={"type": "date"}),
        error_messages={"invalid": "Escribe una fecha válida."},
    )
    date_to = forms.DateField(
        label="Inspeccionada hasta", required=False, widget=forms.DateInput(attrs={"type": "date"}),
        error_messages={"invalid": "Escribe una fecha válida."},
    )
    verdict = forms.ChoiceField(
        label="Veredicto", required=False, choices=[("", "Todos"), *Verdict.choices],
        error_messages={"invalid_choice": "Elige un veredicto de la lista."},
    )
    status = forms.ChoiceField(
        label="Estado", required=False, choices=[("", "Todos"), *InspectionStatus.choices],
        error_messages={"invalid_choice": "Elige un estado de la lista."},
    )
    page = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput,
                              error_messages={"invalid": MISSING_PAGE, "min_value": MISSING_PAGE})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name != "page":
                field.widget.attrs.setdefault("class", "field-input")

    def clean(self):
        data = super().clean()
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            self.add_error("date_to", "La fecha final no puede ser anterior a la inicial.")
        return data

    def filters(self) -> dict:
        """The valid filters only: a field with an error is left out (and shown), the others still apply."""
        self.is_valid()  # cleaned_data keeps only the fields that validated
        return {key: value for key, value in self.cleaned_data.items() if value not in (None, "")}


class ConsultationFilterForm(InspectionFilterForm):
    """Section 13.4: submitted inspections only (no state filter), optionally by official."""

    def __init__(self, *args, officials=None, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields["status"]
        if officials is not None:
            self.fields["author"] = forms.TypedChoiceField(
                label="Funcionario",
                required=False,
                coerce=int,
                empty_value=None,
                choices=[("", "Todos"), *((str(account.pk), account.get_full_name()) for account in officials)],
                error_messages={"invalid_choice": "Elige un funcionario de la lista."},
                widget=forms.Select(attrs={"class": "field-input"}),
            )


def apply_filters(queryset: QuerySet[Inspection], filters: dict) -> QuerySet[Inspection]:
    """Text looks in the snapshot of submitted inspections and in the current housing of drafts."""
    if text := filters.get("q"):
        submitted_text = Q(snapshot_address__icontains=text) | Q(snapshot_neighborhood__icontains=text)
        queryset = queryset.filter(
            Q(code__icontains=text)
            | (Q(status=InspectionStatus.SUBMITTED) & submitted_text)
            | (Q(status=InspectionStatus.DRAFT) & housing_text_filter(text, relation="housing"))
        )
    if "date_from" in filters:
        queryset = queryset.filter(inspection_date__gte=filters["date_from"])
    if "date_to" in filters:
        queryset = queryset.filter(inspection_date__lte=filters["date_to"])
    if "verdict" in filters:  # only final verdicts: a draft's choice is not a verdict yet
        queryset = queryset.filter(status=InspectionStatus.SUBMITTED, verdict=filters["verdict"])
    if "status" in filters:
        queryset = queryset.filter(status=filters["status"])
    if "author" in filters:
        queryset = queryset.filter(author=filters["author"])
    return queryset


def verdict_counts(queryset: QuerySet[Inspection]) -> dict:
    """Submitted inspections by final verdict, and drafts apart, in two aggregate queries."""
    by_verdict = dict(
        queryset.filter(status=InspectionStatus.SUBMITTED).values_list("verdict").annotate(total=Count("pk")).order_by()
    )
    return {
        "submitted": sum(by_verdict.values()),
        "verdicts": [{"value": value, "label": label, "total": by_verdict.get(value, 0)} for value, label in Verdict.choices],
        "drafts": queryset.filter(status=InspectionStatus.DRAFT).count(),
    }


def page_of(queryset: QuerySet[Inspection], form: InspectionFilterForm) -> Page:
    """The requested page; a page that does not exist is reported on the form and the first one is shown."""
    paginator = Paginator(queryset.select_related("housing", "author"), PAGE_SIZE)
    number = form.filters().get("page", 1)
    try:
        return paginator.page(number)
    except EmptyPage:
        form.add_error("page", MISSING_PAGE)
        return paginator.page(1)
