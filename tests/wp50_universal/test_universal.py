from __future__ import annotations

import csv
import io
import json
from datetime import timedelta

import pytest

from thallo.connections.secret import Secret
from thallo.connections.universal import (
    CsvRefused,
    EnvelopeCodec,
    MemoryReplayStore,
    SafeMapping,
    UniversalError,
    export_csv,
    import_csv,
)
from thallo.contracts.clock import FAKE_EPOCH, FakeClock


def test_mapping_rejects_authority_and_transport_fields() -> None:
    for fields in (
        {"email": "email", "status": "approval_state"},
        {"email": "email", "webhook": "external_id"},
        {"Email": "email", "Vendor Webhook URL": "external_id"},
        {"Email": "email", "api-key": "external_id"},
        {"email": "email", "other": "email"},
    ):
        with pytest.raises(ValueError):
            SafeMapping.build(fields)


def test_csv_export_import_is_formula_safe_and_round_trips() -> None:
    mapping = SafeMapping.build({"CRM Name": "name", "Email": "email", "Contact": "phone"})
    rows = [{"name": "=HYPERLINK(\"x\")", "email": "a@example.test", "phone": "'@literal"},
            {"name": "Ada, Inc.\nTeam", "email": "", "phone": "+39 333"}]
    wire = export_csv(rows, mapping)
    text = wire.decode()
    assert "'=HYPERLINK" in text and "''@literal" in text and "+39 333" in text
    assert import_csv(wire, mapping) == rows
    assert list(csv.reader(io.StringIO(text)))[0] == list(mapping.headers)


def test_csv_refuses_unmapped_headers_partial_files_and_oversize() -> None:
    mapping = SafeMapping.build({"email": "email"})
    with pytest.raises(CsvRefused):
        import_csv(b"email,secret\na,b\n", mapping)
    with pytest.raises(CsvRefused):
        import_csv(b"email\na,b\n", mapping)
    with pytest.raises(CsvRefused):
        import_csv(b"x" * (1_048_577), mapping)
    with pytest.raises(CsvRefused):
        export_csv([{"email": "a", "approval_id": "forged"}], mapping)


def _codec(clock: FakeClock, replay: MemoryReplayStore | None = None) -> EnvelopeCodec:
    return EnvelopeCodec(clock, key_id="tenant-signing-key-v1", signing_key=Secret(b"k" * 32),
                         replay_store=replay or MemoryReplayStore())


def test_signed_envelope_round_trip_and_replay_claim() -> None:
    clock = FakeClock(FAKE_EPOCH)
    store = MemoryReplayStore()
    sender = _codec(clock, store)
    receiver = _codec(clock, store)
    raw = sender.encode({"external_id": "crm-4", "email": "a@example.test"})
    result = receiver.decode(raw)
    assert result.payload == {"external_id": "crm-4", "email": "a@example.test"}
    with pytest.raises(UniversalError, match="already been processed"):
        receiver.decode(raw)


def test_signature_freshness_and_replay_are_checked_before_acceptance() -> None:
    clock = FakeClock(FAKE_EPOCH)
    raw = _codec(clock).encode({"name": "Ada"})
    obj = json.loads(raw)
    obj["payload"]["name"] = "Mallory"
    with pytest.raises(UniversalError, match="signature"):
        _codec(clock).decode(json.dumps(obj).encode())

    old_clock = FakeClock(FAKE_EPOCH)
    old = _codec(old_clock).encode({"name": "Ada"})
    old_clock.advance(timedelta(minutes=6))
    with pytest.raises(UniversalError, match="freshness"):
        _codec(old_clock).decode(old)

    future_clock = FakeClock(FAKE_EPOCH + timedelta(minutes=2))
    future = _codec(future_clock).encode({"name": "Ada"})
    with pytest.raises(UniversalError, match="freshness"):
        _codec(clock).decode(future)

    with pytest.raises(UniversalError, match="duplicate JSON"):
        _codec(clock).decode(b'{"version":1,"version":1}')


def test_codec_has_no_destination_or_secret_serialization() -> None:
    clock = FakeClock(FAKE_EPOCH)
    codec = _codec(clock)
    raw = codec.encode({"email": "a@example.test"})
    assert b"tenant-signing-key-v1" in raw
    assert b"kkkk" not in raw
    with pytest.raises(ValueError):
        EnvelopeCodec(clock, key_id="https://example.test/hook", signing_key=Secret(b"k" * 32),
                      replay_store=MemoryReplayStore())
