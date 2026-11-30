"""Public interface of the audit app. Other apps record events only through here.

Failure policy (SPEC-E1, section 7):

- record_event never swallows errors. Validation and database errors reach
  the caller.
- For security-critical state changes, the caller runs the change and
  record_event inside the same transaction.atomic() block, so a failed audit
  write rolls the change back and a rolled-back change leaves no event.
- Failed authentication attempts have no state change to roll back; their
  producers (TA6, TA8) decide how to handle an audit failure, weighing
  availability and denial-of-service risk.
"""

from django.db import models
from django.http import HttpRequest

from .models import AuditEvent


def record_event(
    action: str,
    *,
    actor=None,
    target: models.Model | None = None,
    request: HttpRequest | None = None,
    metadata: dict | None = None,
) -> AuditEvent:
    """Record one audit event and return it.

    actor is the user who acted, or None when unknown (for example a failed
    login for a username that does not exist: never pass that username).
    target is the saved model instance affected, if any. Only the source IP
    is read from request; its body, headers and cookies are never stored.
    """
    target_type, target_id = _target_reference(target)
    return AuditEvent.objects.create(
        action=action,
        actor=actor,
        target_type=target_type,
        target_id=target_id,
        source_ip=_source_ip(request),
        metadata={} if metadata is None else metadata,
    )


def _target_reference(target: models.Model | None) -> tuple[str, str]:
    if target is None:
        return "", ""
    if target.pk is None:
        raise ValueError("The audit target must be saved before it is referenced.")
    return target._meta.label_lower, str(target.pk)


def _source_ip(request: HttpRequest | None) -> str | None:
    # REMOTE_ADDR only. X-Forwarded-For is client-controlled and is not
    # trusted until a reverse proxy is configured for deployment.
    if request is None:
        return None
    return request.META.get("REMOTE_ADDR") or None
