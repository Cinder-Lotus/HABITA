"""Access control for inspection views and HTMX fragments (SPEC-E2, section 10.1; E2-TA7).

Every inspection entry point, full page or fragment, uses one of these
decorators. They answer early at the HTTP boundary:

- 404 when the inspection is missing or someone else's, for every account,
  administrators and superusers included (T-02). It never reveals existence.
- 403 when the account may not create, edit or submit: it lacks an active
  technical authorization, whatever its role or admin privileges (RN-12).
- An author who lost the authorization keeps read-only access to their own
  inspections while the account is active.

They do not replace the domain services, which re-check everything under
row locks: a write is denied even if the authorization changes after the
decorator ran, or if a view forgets its decorator. Domain "not found"
errors raised by the services become 404 here; PermissionDenied becomes
403 through Django.

A write to an inspection that is already submitted, by its authorized
author, gets the answer of section 11: a notice and the read-only view
(a redirect; for HTMX, core.middleware turns it into HX-Redirect). The
404 and 403 checks come first.

Anonymous visitors and accounts that must change their password never
reach these views: LoginRequiredMiddleware and PasswordChangeRequiredMiddleware
stop them first.
"""

from functools import wraps

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect

from accounts.authorization import can_issue_verdicts
from inspections.models import (
    Inspection,
    InspectionElement,
    InspectionEvidence,
    InspectionImmutableError,
    InspectionStatus,
)

SUBMITTED_NOTICE = "Esta inspección ya está presentada y no se puede modificar."


def readable_inspections(user) -> QuerySet[Inspection]:
    """The inspections a user may read in E2: only their own (section 6.1)."""
    if not user.is_authenticated:
        return Inspection.objects.none()
    return Inspection.objects.filter(author_id=user.pk)


def consultable_inspections(user) -> QuerySet[Inspection]:
    """Own inspections, plus every submitted one for an administrative consultant (SPEC-E3, sections 11.1 and 11.3).

    Never includes someone else's draft. Used to resolve evidence files, which are authorized on every request.
    """
    if is_admin_consultant(user):
        return Inspection.objects.filter(Q(author_id=user.pk) | Q(status=InspectionStatus.SUBMITTED))
    return readable_inspections(user)


CONSULT_PERMISSION_APP, CONSULT_PERMISSION_CODENAME = "inspections", "view_all_inspections"


def is_admin_consultant(user) -> bool:
    """SPEC-E3, section 11.2: an active ordinary administrator holding the direct permission.

    Evaluated against the database on every call, without has_perm (true for
    any active superuser) or Django's permission cache; group permissions do not count.
    """
    if not (user.is_authenticated and user.is_active) or user.is_superuser or user.role != user.Role.ADMINISTRATOR:
        return False
    return user.user_permissions.filter(
        content_type__app_label=CONSULT_PERMISSION_APP, codename=CONSULT_PERMISSION_CODENAME
    ).exists()


def inspector_required(view):
    """For views that create inspections: 403 without an active technical authorization."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not can_issue_verdicts(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


def inspection_reader(view):
    """Read access to the inspection in the inspection_id URL argument; the view receives the inspection."""

    @wraps(view)
    def wrapper(request, inspection_id, *args, **kwargs):
        inspection = get_object_or_404(readable_inspections(request.user), pk=inspection_id)
        return view(request, inspection, *args, **kwargs)

    return wrapper


def inspection_writer(view):
    """Write access: 404 unless it is the user's own inspection, then 403 without authorization."""

    @wraps(view)
    def wrapper(request, inspection_id, *args, **kwargs):
        inspection = get_object_or_404(readable_inspections(request.user), pk=inspection_id)
        if not can_issue_verdicts(request.user):
            raise PermissionDenied
        if inspection.status == InspectionStatus.SUBMITTED:
            return _read_only_view(request, inspection)
        try:
            return view(request, inspection, *args, **kwargs)
        except (Inspection.DoesNotExist, InspectionElement.DoesNotExist, InspectionEvidence.DoesNotExist) as error:
            raise Http404 from error
        except InspectionImmutableError:  # submitted after the check above
            return _read_only_view(request, inspection)

    return wrapper


def _read_only_view(request, inspection: Inspection):
    messages.warning(request, SUBMITTED_NOTICE)
    return redirect("inspections:detail", inspection.pk)
