from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.contracts.enums import MediaKind, MediaProvenance
from thallo.contracts.ids import new_id
from thallo.contracts.models import Media, Play, Tenant
from thallo.extensions.webinar import campaign_briefs, clip_brief, schedule_webinar


@pytest.fixture
def planning():
    clock = FakeClock(FAKE_EPOCH)
    tenant = SimpleNamespace(id=new_id(clock), timezone="Europe/Rome", paused=False)
    play = SimpleNamespace(id=new_id(clock), code="B-specialist")
    tx = Mock(tenant_id=tenant.id)
    tx.get.side_effect = lambda cls, key: {Tenant: tenant, Play: play}[cls]
    tx.list_all.return_value = [SimpleNamespace(active=True, play_id=play.id, version=1)]
    tx.insert.side_effect = lambda row: row
    starts = datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
    return tx, play, dict(clock=clock, host=" Ada ", topic="Pump sizing",
                          starts_at=starts, ends_at=starts + timedelta(hours=1))


def test_play_b_month_and_complete_timeline(planning):
    tx, _, details = planning
    session = schedule_webinar(tx, **details)
    assert session.month.isoformat() == "2026-02-01"
    assert session.host == "Ada"
    briefs = campaign_briefs(session)
    assert [brief.kind for brief in briefs] == [
        "promotion", "reminder", "reminder", "attendee_follow_up", "absentee_follow_up",
    ]
    assert "Pump sizing" in briefs[0].instruction
    assert [brief.due_at for brief in briefs[1:3]] == [
        session.starts_at - timedelta(days=1), session.starts_at - timedelta(hours=1),
    ]
    assert all(brief.due_at > session.ends_at for brief in briefs[3:])


def test_trigger_and_late_booking(planning):
    tx, play, details = planning
    play.code = "A"
    with pytest.raises(ValueError, match="Play B"):
        schedule_webinar(tx, **details)
    play.code = "B"
    with pytest.raises(ValueError):
        schedule_webinar(tx, **(details | {"host": " "}))
    tx.insert.assert_not_called()
    starts = details["clock"].now() + timedelta(minutes=45)
    session = schedule_webinar(tx, **(details | {"starts_at": starts}))
    assert campaign_briefs(session)[0].due_at == details["clock"].now()
    assert all(brief.kind != "reminder" for brief in campaign_briefs(session))


def test_clip_uses_actual_recording_and_bounds(planning):
    tx, _, details = planning
    session = schedule_webinar(tx, **details)
    clock = details["clock"]
    recording = Media(id=new_id(clock), created_at=clock.now(), tenant_id=session.tenant_id,
                      kind=MediaKind.VIDEO, provenance=MediaProvenance.CLIENT_CLIP, mime="video/mp4",
                      sha256="a" * 64, size_bytes=100, storage_uri="fixture.mp4", duration_ms=10_000)
    bounds = dict(clock=clock, start_ms=1000, end_ms=4000, editorial_note="Keep the sizing example.")
    with pytest.raises(ValueError, match="completed"):
        clip_brief(session, recording, **bounds)
    clock.advance(seconds=int((session.ends_at - clock.now()).total_seconds()))
    brief = clip_brief(session, recording, **bounds)
    assert (brief.session_id, brief.recording_id) == (session.id, recording.id)
    with pytest.raises(ValueError, match="within"):
        clip_brief(session, recording, **(bounds | {"end_ms": 11_000}))
    for updates in ({"tenant_id": new_id(clock)}, {"provenance": MediaProvenance.GENERATED}):
        with pytest.raises(ValueError, match="real recording"):
            clip_brief(session, recording.model_copy(update=updates), **bounds)
