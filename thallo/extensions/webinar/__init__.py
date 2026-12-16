# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""WP-37 manual webinar planning. Briefs must enter the normal review and delivery paths."""
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, StringConstraints, TypeAdapter

from thallo.contracts.clock import Clock
from thallo.contracts.enums import MediaKind, MediaProvenance
from thallo.contracts.ids import Id, new_id
from thallo.contracts.models import Media, Play, Tenant, TenantRow, fk
from thallo.growth.plays import base_code
from thallo.growth.service import active_model

_text = TypeAdapter(Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)])


class WebinarSession(TenantRow):
    __table__ = "webinar_session"
    __unique__ = (("tenant_id", "month"),)
    play_id: Id = fk("play")
    month: date
    host: str
    topic: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime


def schedule_webinar(tx, *, clock: Clock, host: str, topic: str,
                     starts_at: datetime, ends_at: datetime) -> WebinarSession:
    """Reserve one session per tenant-local calendar month in the tenant transaction."""
    now = clock.now()
    starts_at = TypeAdapter(AwareDatetime).validate_python(starts_at).astimezone(UTC)
    ends_at = TypeAdapter(AwareDatetime).validate_python(ends_at).astimezone(UTC)
    if not now < starts_at < ends_at:
        raise ValueError("the session must start in the future and end after it starts")
    tenant = tx.get(Tenant, tx.tenant_id)
    if tenant is None or tenant.paused:
        raise ValueError("an active tenant is required")
    model = active_model(tx)
    play = tx.get(Play, model.play_id) if model and model.active and model.play_id else None
    if play is None or base_code(play.code) != "B":
        raise ValueError("the webinar loop requires an active Play B")
    local_month = starts_at.astimezone(ZoneInfo(tenant.timezone)).date().replace(day=1)
    return tx.insert(WebinarSession(
        id=new_id(clock), tenant_id=tenant.id, play_id=play.id, created_at=now,
        month=local_month, host=_text.validate_python(host), topic=_text.validate_python(topic),
        starts_at=starts_at, ends_at=ends_at,
    ))


@dataclass(frozen=True)
class WebinarBrief:
    kind: str
    due_at: datetime
    audience: str
    instruction: str


def campaign_briefs(session: WebinarSession) -> tuple[WebinarBrief, ...]:
    """Plan review inputs. The caller supplies approved links and reconciles attendance."""
    return (
        WebinarBrief("promotion", max(session.created_at, session.starts_at - timedelta(days=14)),
                     "Prospective registrants", f"Invite people to {session.topic}, hosted by {session.host}. "
                     "Confirm the local start time and include the approved registration link."),
        *(WebinarBrief("reminder", due, "Confirmed registrants",
                       "Confirm the local start time and include the approved joining instructions.")
          for offset in (timedelta(days=1), timedelta(hours=1))
          if (due := session.starts_at - offset) > session.created_at),
        WebinarBrief("attendee_follow_up", session.ends_at + timedelta(days=1), "Confirmed attendees",
                     "Thank attendees and add the approved replay or resource when available."),
        WebinarBrief("absentee_follow_up", session.ends_at + timedelta(days=1), "Confirmed registrants who missed it",
                     "Offer the approved replay or resource when available."),
    )


@dataclass(frozen=True)
class ClipBrief:
    session_id: Id
    recording_id: Id
    start_ms: int
    end_ms: int
    editorial_note: str
    instruction: str = (
        "Cut vertically and caption the recorded words. Check claim context, likeness and voice consent "
        "through the normal review gate before publication."
    )


def clip_brief(session: WebinarSession, recording: Media, *, clock: Clock, start_ms: int,
               end_ms: int, editorial_note: str) -> ClipBrief:
    """Describe an editor-selected excerpt of a real session recording."""
    if clock.now() < session.ends_at:
        raise ValueError("clip briefs need a completed session")
    if (recording.tenant_id != session.tenant_id or recording.kind != MediaKind.VIDEO
            or recording.provenance not in {MediaProvenance.CLIENT_CLIP, MediaProvenance.PERSON_RECORDING}):
        raise ValueError("select a real recording belonging to this tenant")
    if recording.duration_ms is None or not 0 <= start_ms < end_ms <= recording.duration_ms:
        raise ValueError("the excerpt must be within the recording")
    return ClipBrief(session.id, recording.id, start_ms, end_ms, _text.validate_python(editorial_note))
