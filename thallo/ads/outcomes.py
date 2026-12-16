# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Offline outcomes back to the ad platforms. A person starts every upload and sees the list first.

Who is included, all of it required: the client's region policy says `{"ad_outcomes": {"allowed": true}}`;
the person gave a separate yes (`ad_consent`) that stands, recorded by a live person; that yes was given
before the outcome is sent and no later withdrawal (of it, or of being contacted) exists; and the person
came from an ad on that platform. Contact details are normalised and SHA-256 hashed here, so nothing raw
reaches a request, a file, the log or the upload ledger. Hashed contact data is still personal data.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from thallo.ads.csvio import write_csv
from thallo.ads.desk import AdsDesk, AdsError
from thallo.ads.records import AdConsent, AdOutcomeUpload, OutcomeEvent, Platform, UploadStatus
from thallo.contracts import connection as c
from thallo.contracts.actors import Actor, SessionVerifier
from thallo.contracts.enums import ConnectionMode, ConsentScope, HumanOnlyAction, OutcomeKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import (
    Ad,
    Booking,
    Consent,
    Deal,
    Lead,
    Outcome,
    Person,
    RegionPolicy,
    Touch,
)
from thallo.contracts.states import LeadState
from thallo.leads.consent import current_policy
from thallo.leads.desk import norm_email, norm_phone

MAX_EVENTS = 500
_QUALIFIED_ROUTES = frozenset({"hot", "warm"})


@dataclass(frozen=True)
class Event:
    kind: OutcomeEvent
    subject_id: str
    consent_id: str
    event_id: str
    at: datetime
    email_sha256: str | None
    phone_sha256: str | None
    value: Decimal | None
    currency: str | None

    def wire(self) -> dict[str, Any]:
        return {"kind": self.kind.value, "event_id": self.event_id,
                "at": self.at.astimezone(UTC).isoformat(timespec="seconds"),
                "email_sha256": self.email_sha256, "phone_sha256": self.phone_sha256,
                "value": None if self.value is None else f"{self.value:.2f}", "currency": self.currency}


def _sha(v: str | None) -> str | None:
    return hashlib.sha256(v.encode()).hexdigest() if v else None


def policy_allows(desk: AdsDesk) -> bool:
    p = current_policy(desk.tx.list_all(RegionPolicy), desk.tenant().region_code, desk.clock.now())
    rule = p.rules.get("ad_outcomes") if p is not None and isinstance(p.rules, dict) else None
    return isinstance(rule, dict) and rule.get("allowed") is True


def standing_consent(desk: AdsDesk, person_id: str) -> AdConsent | None:
    now = desk.clock.now()
    rows = [r for r in desk.tx.list_all(AdConsent, person_id=person_id)]
    live = [r for r in rows if r.given_at <= now and r.withdrawn_at is None]
    off = [r.withdrawn_at for r in rows if r.withdrawn_at]
    off += [x.withdrawn_at for x in desk.tx.list_all(Consent, person_id=person_id)
            if x.withdrawn_at and ConsentScope.CONTACT in x.scopes]
    latest = max(off, default=None)
    live = [r for r in live if latest is None or r.given_at > latest]
    return max(live, key=lambda r: (r.given_at, r.id), default=None)


def record_consent(desk: AdsDesk, person_id: str, evidence: str, *, actor: Actor,
                   verifier: SessionVerifier) -> AdConsent:
    human = desk._human(actor, verifier, HumanOnlyAction.CONSENT_CALL)
    desk._log(human, "ads.consent_recorded", "person", person_id)
    desk._get(Person, person_id)
    if not evidence.strip():
        raise AdsError("bad_evidence", "say how and when they agreed")
    r = AdConsent(id=new_id(desk.clock), created_at=desk.clock.now(), tenant_id=desk.tenant_id, person_id=person_id,
                  evidence=evidence.strip()[:300], given_at=desk.clock.now(), recorded_by=human.id)
    desk.tx.insert(r)
    return r


def withdraw_consent(desk: AdsDesk, consent_id: str, *, actor: Actor, verifier: SessionVerifier) -> None:
    human = desk._human(actor, verifier, HumanOnlyAction.CONSENT_CALL)
    desk._log(human, "ads.consent_withdrawn", "ad_consent", consent_id)
    row = desk._get(AdConsent, consent_id)
    if row.withdrawn_at is None:
        desk.tx.update(AdConsent, row.id, withdrawn_at=desk.clock.now())


def events(desk: AdsDesk, platform: Platform) -> list[Event]:
    if not policy_allows(desk):
        return []
    tx, currency = desk.tx, desk.tenant().currency
    ads = {a.id for a in tx.list_all(Ad, platform=platform.value)}
    touches = {t.id for t in tx.list_all(Touch) if t.ad_id in ads}
    done = {(u.kind, u.subject_id) for u in tx.list_all(AdOutcomeUpload, platform=platform)}
    out: list[Event] = []
    for lead in tx.list_all(Lead):
        if not {lead.first_touch_id, lead.last_touch_id} & touches:
            continue
        consent = standing_consent(desk, lead.person_id)
        person = tx.get(Person, lead.person_id)
        if consent is None or person is None:
            continue
        email = _sha(norm_email(person.email))
        # Only Google takes a phone hash in this normal form; the others get an email hash or nothing.
        phone = _sha(norm_phone(person.phone)) if platform is Platform.GOOGLE_ADS else None
        if not (email or phone):
            continue

        def add(kind: OutcomeEvent, subject: str, at: datetime, value: Decimal | None = None, *,
                _c: AdConsent = consent, _e: str | None = email, _p: str | None = phone) -> None:
            if (kind, subject) not in done:
                eid = hashlib.sha256(f"{desk.tenant_id}:{platform.value}:{kind.value}:{subject}".encode()).hexdigest()
                out.append(Event(kind, subject, _c.id, eid[:40], at, _e, _p, value,
                                 currency if value is not None else None))

        if lead.route is not None and lead.route.value in _QUALIFIED_ROUTES and lead.state is not LeadState.PARKED:
            add(OutcomeEvent.QUALIFIED, lead.id, lead.clock_started_at or lead.created_at)
        for b in tx.list_all(Booking, lead_id=lead.id):
            add(OutcomeEvent.BOOKED, b.id, b.created_at)
        for d in tx.list_all(Deal, lead_id=lead.id):
            for o in tx.list_all(Outcome, deal_id=d.id):
                if o.kind is OutcomeKind.WON:
                    add(OutcomeEvent.WON, o.id, o.occurred_at, o.amount)
    return sorted(out, key=lambda e: (e.at, e.event_id))[:MAX_EVENTS]


def _people(desk: AdsDesk, platform: Platform) -> list[dict[str, Any]]:
    """People who came from an ad here, so a person can record or withdraw their yes. No contact details."""
    ads = {a.id for a in desk.tx.list_all(Ad, platform=platform.value)}
    touches = {t.id for t in desk.tx.list_all(Touch) if t.ad_id in ads}
    seen: dict[str, dict[str, Any]] = {}
    for lead in desk.tx.list_all(Lead):
        person = desk.tx.get(Person, lead.person_id)
        if person is not None and {lead.first_touch_id, lead.last_touch_id} & touches:
            yes = standing_consent(desk, person.id)
            seen[person.id] = {"person_id": person.id, "name": person.display_name or "No name given",
                               "consent_id": yes.id if yes else None}
    return list(seen.values())[:200]


def preview(desk: AdsDesk, platform: Platform) -> dict[str, Any]:
    ev = events(desk, platform)
    blob = json.dumps([e.wire() for e in ev], sort_keys=True, separators=(",", ":"))
    return {"policy_allows": policy_allows(desk), "people": _people(desk, platform),
            "sha256": hashlib.sha256(blob.encode()).hexdigest(),
            "counts": {k.value: sum(1 for e in ev if e.kind is k) for k in OutcomeEvent}, "total": len(ev)}


def begin(desk: AdsDesk, platform: Platform, shown_sha: str, *, actor: Actor,
          verifier: SessionVerifier) -> tuple[list[str], c.AdsRequest, list[Event]]:
    """Claim every row first, then send. A row is never claimed twice."""
    human = desk._human(actor, verifier, HumanOnlyAction.CONSENT_CALL)
    desk._log(human, "ads.outcomes_started", payload={"platform": platform.value, "shown": shown_sha})
    desk._not_paused()
    ev = events(desk, platform)
    if not ev:
        raise AdsError("nothing", "there is nothing to send that has a standing yes")
    if preview(desk, platform)["sha256"] != shown_sha:
        raise AdsError("changed", "the list changed after it was shown; read it again")
    ids = []
    for e in ev:
        row = AdOutcomeUpload(id=new_id(desk.clock), created_at=desk.clock.now(), tenant_id=desk.tenant_id,
                              platform=platform, kind=e.kind, subject_id=e.subject_id, ad_consent_id=e.consent_id,
                              status=UploadStatus.CLAIMED, uploaded_by=human.id)
        desk.tx.insert(row)
        ids.append(row.id)
    req = c.AdsRequest(tenant_id=desk.tenant_id, idempotency_key=f"ad-outcomes:{ids[0]}",
                       action=c.AdsAction.UPLOAD_OUTCOMES, platform=platform.value,
                       payload={"events": [e.wire() for e in ev]})
    return ids, req, ev


def finish(desk: AdsDesk, ids: list[str], served: Any | None) -> str:
    from thallo.ads.desk import SYSTEM

    desk._log(SYSTEM, "ads.outcomes_answer", payload={"rows": len(ids)})
    if served is not None and served.mode is ConnectionMode.MANUAL:
        status = UploadStatus.MANUAL
    elif served is not None and served.result.status == "done" and served.result.output.status == "uploaded":
        status = UploadStatus.SENT
    else:
        status = UploadStatus.FAILED
    for i in ids:
        desk.tx.update(AdOutcomeUpload, i, status=status, provider=served.provider if served else None)
    return status.value


def hashed_csv(ev: list[Event]) -> str:
    cols = ["kind", "event_id", "at", "email_sha256", "phone_sha256", "value", "currency"]
    return write_csv(cols, [[e.wire()[k] for k in cols] for e in ev])


__all__ = ["Event", "begin", "events", "finish", "hashed_csv", "policy_allows", "preview", "record_consent",
           "standing_consent", "withdraw_consent"]
