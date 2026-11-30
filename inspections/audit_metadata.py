"""Metadata of the inspection audit events, validated by their producer (SPEC-E2, section 10.2; SPEC-E3, section 14).

The audit app checks only which keys are allowed; these functions check the
values. The domain services record the events inside their transactions.
"""

from inspections import catalog
from inspections.models import EvidenceKind, Inspection, InspectionEvidence, InspectionStatus, Verdict


def inspection_created_metadata(inspection: Inspection) -> dict[str, str]:
    return {"catalog_version": _published_catalog_version(inspection)}


def inspection_submitted_metadata(inspection: Inspection) -> dict[str, str]:
    if inspection.status != InspectionStatus.SUBMITTED:
        raise ValueError("Only a submitted inspection produces submission metadata.")
    if inspection.verdict not in Verdict.values:
        raise ValueError("The submitted verdict is not one of the approved verdicts.")
    if not inspection.form_version.strip():
        raise ValueError("A submitted inspection needs its form version.")
    return {
        "verdict": inspection.verdict,
        "catalog_version": _published_catalog_version(inspection),
        "form_version": inspection.form_version,
    }


def _published_catalog_version(inspection: Inspection) -> str:
    if inspection.catalog_version not in catalog.CATALOGS:
        raise ValueError("The inspection refers to an unpublished catalog version.")
    return inspection.catalog_version



def evidence_metadata(evidence: InspectionEvidence) -> dict[str, int | str]:
    """Metadata of evidence_added, evidence_removed and evidence_downloaded (SPEC-E3, section 14).

    The event's target is the inspection; the metadata identifies the evidence
    row and its kind, never its name, description, storage key, hash or content.
    """
    if not isinstance(evidence.pk, int) or evidence.pk <= 0:
        raise ValueError("Only a stored evidence produces audit metadata.")
    if evidence.kind not in EvidenceKind.values:
        raise ValueError("The evidence kind is not one of the approved kinds.")
    return {"evidence_id": evidence.pk, "kind": evidence.kind}
