"""Forms of the inspection steps (SPEC-E2, section 8).

Forms only parse the request: they turn text into typed values and report
missing or malformed fields. The rules (provisional value sets, local date,
catalog, conditional fields, completeness) live in the domain services; their
ValidationError is mapped back onto the form fields with add_service_errors,
so each rule is defined once.

Only the fields a step edits exist here: authorship, state, code, versions,
snapshot and dates of the record are never read from the request.
"""

from django import forms
from django.core.exceptions import ValidationError

from inspections import catalog
from inspections.catalog import FindingCategory, Severity
from inspections.models import (
    EVIDENCE_DESCRIPTION_MAX_LENGTH,
    FINDING_DETAIL_MAX_LENGTH,
    INSURER_MAX_LENGTH,
    LOCATION_MAX_LENGTH,
    ElementCondition,
    InsuranceStatus,
    Verdict,
)
from inspections.services import TYPE_LOCKED_MESSAGE, FindingData
from properties.choices import (
    ADDRESS_MAX_LENGTH,
    COMMUNE_MAX,
    COMMUNE_MIN,
    NEIGHBORHOOD_MAX_LENGTH,
    HousingType,
)

INVALID_CHOICE = "Elige una opción de la lista."
INVALID_NUMBER = "Escribe un número entero."


class StepForm(forms.Form):
    """Shared behavior: styled controls, errors coming from the services and HTMX redraws.

    REFRESH_FIELDS are the fields whose change redraws, without saving, the
    block DEPENDENT_ID that depends on them. Only that block is swapped, so
    the control the user just changed keeps its value and focus, and a newer
    redraw replaces one still in flight.
    """

    REFRESH_FIELDS: tuple[str, ...] = ()
    DEPENDENT_ID = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.RadioSelect, forms.CheckboxSelectMultiple, forms.CheckboxInput)):
                field.widget.attrs.setdefault("class", "field-input")

    @classmethod
    def typed_values(cls, post) -> dict:
        """What the user typed, as initial values for an unvalidated redraw."""
        values = {}
        for name, field in cls.base_fields.items():
            if isinstance(field, forms.MultipleChoiceField):
                values[name] = post.getlist(name)
            elif name in post:
                values[name] = post.get(name)
        return values

    def enable_refresh(self, url: str) -> None:
        """Changing a REFRESH_FIELDS control redraws the form through HTMX (an ordinary button does it without JavaScript)."""
        refresh = {
            "hx-post": url,
            "hx-vals": '{"refresh": "1"}',
            "hx-target": f"#{self.DEPENDENT_ID}",
            "hx-select": f"#{self.DEPENDENT_ID}",
            "hx-swap": "outerHTML",
            "hx-sync": "closest form:replace",
        }
        for name in self.REFRESH_FIELDS:
            self.fields[name].widget.attrs.update(refresh)

    def add_service_errors(self, error: ValidationError) -> None:
        """Show a service ValidationError next to its field, or above the form when no field matches."""
        if not hasattr(error, "error_dict"):
            self.add_error(None, error)
            return
        for name, field_errors in error.message_dict.items():
            self.add_error(name if name in self.fields else None, field_errors)


class HousingStepForm(StepForm):
    """Step 1: housing data and inspection date (RF-06)."""

    address = forms.CharField(
        label="Dirección",
        max_length=ADDRESS_MAX_LENGTH,
        error_messages={"required": "Indica la dirección."},
    )
    neighborhood = forms.CharField(
        label="Barrio",
        max_length=NEIGHBORHOOD_MAX_LENGTH,
        error_messages={"required": "Indica el barrio."},
    )
    commune = forms.TypedChoiceField(
        label="Comuna",
        coerce=int,
        choices=[("", "Elige la comuna"), *((number, str(number)) for number in range(COMMUNE_MIN, COMMUNE_MAX + 1))],
        help_text="Comunas urbanas 1 a 22 (valores provisionales; no incluye la zona rural).",
        error_messages={"required": "Elige la comuna.", "invalid_choice": INVALID_CHOICE},
    )
    housing_type = forms.ChoiceField(
        label="Tipo de vivienda",
        choices=[("", "Elige el tipo"), *HousingType.choices],
        error_messages={"required": "Elige el tipo de vivienda.", "invalid_choice": INVALID_CHOICE},
    )
    floors = forms.IntegerField(
        label="Número de pisos",
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        error_messages={"required": "Indica el número de pisos.", "invalid": INVALID_NUMBER},
    )
    inspection_date = forms.DateField(
        label="Fecha de la inspección",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        error_messages={
            "required": "Indica la fecha de la inspección.",
            "invalid": "Escribe una fecha válida (aaaa-mm-dd).",
        },
    )


class ElementForm(StepForm):
    """Step 2: one evaluated element with its findings (RF-08, RF-09, RN-05).

    Options come from the inspection's own catalog version and from the
    element type being edited, so findings of another type are never offered.
    The detail of an "other" option goes in the detail field of its category.
    """

    element_type = forms.ChoiceField(
        label="Tipo de elemento",
        error_messages={"required": "Elige el tipo de elemento.", "invalid_choice": INVALID_CHOICE},
    )
    condition = forms.ChoiceField(
        label="Estado observado",
        choices=ElementCondition.choices,
        widget=forms.RadioSelect,
        error_messages={"required": "Indica si el elemento tiene daños.", "invalid_choice": INVALID_CHOICE},
    )
    location = forms.CharField(
        label="Ubicación",
        max_length=LOCATION_MAX_LENGTH,
        help_text="Por ejemplo: muro de fachada, primer piso.",
        error_messages={"required": "Indica la ubicación del elemento."},
    )
    severity = forms.ChoiceField(
        label="Severidad",
        choices=Severity.choices,
        widget=forms.RadioSelect,
        required=False,
        error_messages={"invalid_choice": INVALID_CHOICE},
    )
    findings = forms.MultipleChoiceField(
        label="Daños y grietas observados",
        widget=forms.CheckboxSelectMultiple,
        required=False,
        error_messages={"invalid_choice": INVALID_CHOICE},
    )
    damage_other_detail = forms.CharField(label="Detalle de «Otro daño»", max_length=FINDING_DETAIL_MAX_LENGTH, required=False)
    crack_other_detail = forms.CharField(
        label="Detalle de «Otra fisura o grieta»", max_length=FINDING_DETAIL_MAX_LENGTH, required=False
    )
    description = forms.CharField(
        label="Descripción",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Con daños: lo observado. Sin daños: qué se revisó.",
        error_messages={"required": "Describe lo observado."},
    )

    DETAIL_FIELDS = {FindingCategory.DAMAGE: "damage_other_detail", FindingCategory.CRACK: "crack_other_detail"}
    REFRESH_FIELDS = ("element_type", "condition")
    DEPENDENT_ID = "element-dependent"

    def __init__(self, *args, catalog_version: str, locked_type: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.catalog_version = catalog_version
        if locked_type:  # an element with evidence keeps its type (SPEC-E3, section 9.5); the service enforces it
            self.initial["element_type"] = locked_type
            self.fields["element_type"].disabled = True
            self.fields["element_type"].help_text = TYPE_LOCKED_MESSAGE
        element_types = catalog.get_catalog(catalog_version).element_types
        self.fields["element_type"].choices = [("", "Elige el tipo"), *((item.code, item.label) for item in element_types)]
        self.options = {option.code: option for option in catalog.options_for(catalog_version, self.selected_type)}
        self.fields["findings"].choices = [(option.code, option.label) for option in self.options.values()]

    @property
    def selected_type(self) -> str:
        return self["element_type"].value() or ""

    @property
    def shows_damage_fields(self) -> bool:
        """Severity and findings belong to damaged elements: hidden once "sin daños" is chosen, unless they hold an error."""
        if self["condition"].value() != ElementCondition.NO_DAMAGE_OBSERVED:
            return True
        return self.is_bound and bool(self["severity"].errors or self["findings"].errors)

    def finding_groups(self) -> list[dict]:
        """Findings checkboxes grouped by category, each with the detail field of its "other" option."""
        boxes = list(self["findings"])
        return [
            {
                "label": category.label,
                "boxes": [box for box in boxes if self.options[box.data["value"]].category == category],
                "detail": self[self.DETAIL_FIELDS[category]],
            }
            for category in FindingCategory
        ]

    def element_data(self) -> dict:
        """Keyword arguments for add_element and update_element."""
        data = self.cleaned_data
        return {
            "element_type": data["element_type"],
            "condition": data["condition"],
            "location": data["location"],
            "description": data["description"],
            "severity": data["severity"] or None,
            "findings": [FindingData(code, self._detail(code)) for code in data["findings"]],
        }

    def _detail(self, code: str) -> str:
        option = self.options[code]
        return self.cleaned_data[self.DETAIL_FIELDS[option.category]] if option.requires_detail else ""

    @classmethod
    def initial_for(cls, element) -> dict:
        findings = list(element.findings.all())
        initial = {
            "element_type": element.element_type,
            "condition": element.condition,
            "location": element.location,
            "severity": element.severity or "",
            "description": element.description,
            "findings": [finding.code for finding in findings],
        }
        for finding in findings:
            if finding.detail:
                initial[cls.DETAIL_FIELDS[finding.category]] = finding.detail
        return initial


class InsuranceForm(StepForm):
    """Step 3: insurance (RF-11, RN-07). The insurer field appears when the answer is "Sí"."""

    REFRESH_FIELDS = ("status",)
    DEPENDENT_ID = "insurer-section"

    status = forms.ChoiceField(
        label="¿La vivienda tiene seguro?",
        choices=InsuranceStatus.choices,
        widget=forms.RadioSelect,
        error_messages={"required": "Indica si la vivienda tiene seguro.", "invalid_choice": INVALID_CHOICE},
    )
    insurer = forms.CharField(label="Aseguradora", max_length=INSURER_MAX_LENGTH, required=False)
    notes = forms.CharField(label="Notas", widget=forms.Textarea(attrs={"rows": 3}), required=False)

    @property
    def shows_insurer(self) -> bool:
        """Hidden unless the answer is "Sí"; a stale value with another answer is shown with its error, never dropped."""
        if self["status"].value() == InsuranceStatus.YES:
            return True
        return self.is_bound and bool(self["insurer"].errors)


class VerdictForm(StepForm):
    """Step 4: verdict, texts and, without damaged elements, the no-damage justification (RF-12, section 6.4).

    Nothing preselects the verdict (RN-03, T-09). A draft may leave every field
    empty; submission requires them. The justification field exists only
    when it applies: without it, the saved justification is kept (the
    save_verdict_step contract), never cleared by omission.
    """

    verdict = forms.ChoiceField(
        label="Veredicto de habitabilidad",
        choices=[*Verdict.choices, ("", "Sin decidir todavía")],
        widget=forms.RadioSelect,
        required=False,
        help_text="Es tu dictamen técnico; ninguna severidad lo calcula. Obligatorio para presentar.",
        error_messages={"invalid_choice": INVALID_CHOICE},
    )
    observations = forms.CharField(
        label="Observaciones",
        widget=forms.Textarea(attrs={"rows": 4}),
        required=False,
        help_text="Obligatorias para presentar.",
    )
    recommendations = forms.CharField(
        label="Recomendaciones",
        widget=forms.Textarea(attrs={"rows": 4}),
        required=False,
        help_text="Obligatorias para presentar.",
    )
    no_damage_justification = forms.CharField(
        label="Justificación de ausencia de daños",
        widget=forms.Textarea(attrs={"rows": 3}),
        required=False,
        help_text="Ningún elemento tiene daños: justifícalo para poder presentar.",
    )

    def __init__(self, *args, asks_justification: bool, **kwargs):
        super().__init__(*args, **kwargs)
        if not asks_justification:
            del self.fields["no_damage_justification"]

    def step_data(self) -> dict:
        """Keyword arguments for save_verdict_step.

        The justification goes only if the posted form carried its field: a
        page opened while the field was not shown (for example before a damaged
        element was removed in another tab) keeps the saved justification.
        """
        data = dict(self.cleaned_data)
        if "no_damage_justification" not in self.data:
            data.pop("no_damage_justification", None)
        return data


class ElementRemovalForm(forms.Form):
    """The number of evidence items the user confirmed removing with an element; anything else counts as no confirmation."""

    confirm_evidence_removal = forms.IntegerField(required=False, min_value=0)

    def confirmed_count(self) -> int | None:
        return self.cleaned_data["confirm_evidence_removal"] if self.is_valid() else None


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


# What the file picker offers; only a hint for the device: the server validates the content (SPEC-E3, section 7).
EVIDENCE_ACCEPT = "image/jpeg,image/png,image/webp,video/mp4"


class EvidenceUploadForm(forms.Form):
    """Step 3 file controls (SPEC-E3, section 15). It only renders them: the files are received by
    ``evidence_upload`` and validated by the evidence services, never by this form."""

    files = forms.FileField(
        label="Elegir fotos o videos",
        required=False,
        widget=MultipleFileInput(attrs={"accept": EVIDENCE_ACCEPT, "class": "field-input"}),
    )
    camera = forms.FileField(
        label="Tomar una foto con la cámara",
        required=False,
        widget=forms.FileInput(attrs={"accept": "image/*", "capture": "environment", "class": "field-input"}),
    )


class EvidenceDescriptionForm(StepForm):
    """The description of one saved evidence item; it is also its alternative text (SPEC-E3, section 9.3)."""

    description = forms.CharField(
        label="Descripción",
        max_length=EVIDENCE_DESCRIPTION_MAX_LENGTH,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="También es el texto alternativo de la evidencia.",
        error_messages={"max_length": f"La descripción admite como máximo {EVIDENCE_DESCRIPTION_MAX_LENGTH} caracteres."},
    )


class ConfirmationForm(StepForm):
    """Step 6: the explicit confirmation required to submit (RF-13, RN-09)."""

    confirmed = forms.BooleanField(
        label="Confirmo que revisé la información y que el veredicto es mi dictamen técnico.",
        required=False,
    )
