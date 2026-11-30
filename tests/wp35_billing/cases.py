from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from thallo.contracts.enums import ApprovalMethod, ApprovalSubject, Language, TouchKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import Approval, Booking, Lead, Person, Publication, Touch
from thallo.contracts.states import BookingState
from thallo.reports.targets import parse_period, period_of, previous_period


def last_month(clock) -> tuple[str, datetime]:  # noqa: ANN001
    """The finished month before now, and a moment ten days into it."""
    period = previous_period(period_of(clock.now()))
    return period, parse_period(period)[0] + timedelta(days=10)


def approval(tx, clock, t, user, at, **over):  # noqa: ANN001, ANN003, ANN201
    f = {"subject_kind": ApprovalSubject.BUNDLE, "subject_id": new_id(clock), "approver_id": user, "approved_at": at,
         "expires_at": at + timedelta(days=1), "method": ApprovalMethod.PER_BUNDLE, **over}
    digest = hashlib.sha256(b"x").hexdigest()
    return tx.insert(Approval(id=new_id(clock), created_at=at, tenant_id=t, content_hash=digest, **f))


def publication(tx, clock, t, approval_id, at, **over):  # noqa: ANN001, ANN003, ANN201
    f = {"sent_at": at, "readback_at": at, "readback_ok": True, **over}
    return tx.insert(Publication(id=new_id(clock), created_at=at, tenant_id=t, variant_id=new_id(clock),
                                 approval_id=approval_id, idempotency_key=new_id(clock),
                                 content_sha256=hashlib.sha256(b"y").hexdigest(), **f))


def booking(tx, clock, t, at, **over):  # noqa: ANN001, ANN003, ANN201
    now = clock.now()
    person = tx.insert(Person(id=new_id(clock), created_at=now, tenant_id=t, display_name="Visitor",
                              language=Language.IT))
    touch = tx.insert(Touch(id=new_id(clock), created_at=now, tenant_id=t, kind=TouchKind.FORM, person_id=person.id,
                            occurred_at=now))
    lead = tx.insert(Lead(id=new_id(clock), created_at=now, tenant_id=t, person_id=person.id, first_touch_id=touch.id))
    f = {"state": BookingState.BOOKED, "kind": "visit", "starts_at": at, **over}
    return tx.insert(Booking(id=new_id(clock), created_at=now, tenant_id=t, lead_id=lead.id, **f))
