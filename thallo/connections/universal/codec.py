# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Signed universal envelopes with clock-based freshness and atomic replay claims.

The codec only encodes and verifies bytes. A caller owns transport and must supply
an atomic replay store for durable, multi-process inbound processing.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from thallo.connections.secret import Secret
from thallo.contracts.clock import Clock
from thallo.contracts.ids import is_id, new_id

MAX_ENVELOPE_BYTES = 1_048_576
_KEY_ID = re.compile(r"[A-Za-z0-9._-]{1,64}\Z", re.ASCII)


class UniversalError(ValueError):
    """An envelope failed structural, signature, freshness, or replay validation."""


class ReplayStore(Protocol):
    """Implement as an atomic insert-if-absent keyed by message id, with expiry cleanup."""

    def claim_once(self, message_id: str, expires_at: datetime, now: datetime) -> bool: ...


class MemoryReplayStore:
    """Thread-safe test/manual replay contract. Production wiring must use durable storage."""

    def __init__(self) -> None:
        self._seen: dict[str, datetime] = {}
        self._lock = threading.Lock()

    def claim_once(self, message_id: str, expires_at: datetime, now: datetime) -> bool:
        with self._lock:
            self._seen = {key: expiry for key, expiry in self._seen.items() if expiry > now}
            if message_id in self._seen:
                return False
            self._seen[message_id] = expires_at
            return True


@dataclass(frozen=True)
class Envelope:
    message_id: str
    issued_at: datetime
    expires_at: datetime
    payload: dict[str, Any]
    key_id: str


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise UniversalError("timestamps must include a timezone")
    return value.astimezone(UTC)


def _canonical(value: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise UniversalError("envelope values must be finite JSON data") from None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise UniversalError("duplicate JSON keys are refused")
        out[key] = value
    return out


class EnvelopeCodec:
    """HMAC-SHA256 envelope codec; signing keys are held only as a redacted Secret."""

    def __init__(self, clock: Clock, *, key_id: str, signing_key: Secret, replay_store: ReplayStore,
                 max_age: timedelta = timedelta(minutes=5), future_skew: timedelta = timedelta(seconds=30)) -> None:
        if not _KEY_ID.fullmatch(key_id) or any(part in key_id.lower() for part in ("http", "url", "webhook")):
            raise ValueError("key_id must be a non-URL identifier")
        if not isinstance(signing_key, Secret) or signing_key.size() < 32:
            raise ValueError("the signing key must be a Secret containing at least 32 bytes")
        if max_age <= timedelta(0) or future_skew < timedelta(0):
            raise ValueError("max_age must be positive and future_skew cannot be negative")
        self._clock = clock
        self._key_id = key_id
        self._key = signing_key
        self._replay = replay_store
        self._max_age = max_age
        self._future_skew = future_skew

    def encode(self, payload: Mapping[str, Any], *, message_id: str | None = None) -> bytes:
        """Create signed bytes only. No transport or destination is configured or invoked."""
        now = _utc(self._clock.now())
        mid = message_id or new_id(self._clock)
        if not is_id(mid):
            raise UniversalError("message_id must be a UUIDv7")
        if not isinstance(payload, Mapping):
            raise UniversalError("payload must be a JSON object")
        body = {
            "version": 1,
            "message_id": mid,
            "issued_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": (now + self._max_age).isoformat().replace("+00:00", "Z"),
            "key_id": self._key_id,
            "payload": dict(payload),
        }
        signed = _canonical(body)
        wire = _canonical({**body, "signature": hmac.new(self._key.reveal_bytes(), signed, hashlib.sha256).hexdigest()})
        if len(wire) > MAX_ENVELOPE_BYTES:
            raise UniversalError("the envelope is over 1 MB")
        return wire

    def decode(self, wire: bytes) -> Envelope:
        """Verify signature and time bounds, then atomically claim the id against replay."""
        if len(wire) > MAX_ENVELOPE_BYTES:
            raise UniversalError("the envelope is over 1 MB")
        try:
            obj = json.loads(wire.decode("utf-8"), object_pairs_hook=_unique_object,
                             parse_constant=lambda _value: (_ for _ in ()).throw(UniversalError("invalid JSON number")))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise UniversalError("the envelope is not valid UTF-8 JSON") from None
        required = {"version", "message_id", "issued_at", "expires_at", "key_id", "payload", "signature"}
        if not isinstance(obj, dict) or set(obj) != required or obj["version"] != 1:
            raise UniversalError("the envelope shape or version is invalid")
        if obj["key_id"] != self._key_id or not isinstance(obj["signature"], str):
            raise UniversalError("the signing key is not recognized")
        signature = obj.pop("signature")
        expected = hmac.new(self._key.reveal_bytes(), _canonical(obj), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise UniversalError("the envelope signature is invalid")
        identity_ok = isinstance(obj["message_id"], str) and is_id(obj["message_id"])
        if not identity_ok or not isinstance(obj["payload"], dict):
            raise UniversalError("the envelope identity or payload is invalid")
        try:
            issued = _utc(datetime.fromisoformat(obj["issued_at"].replace("Z", "+00:00")))
            expires = _utc(datetime.fromisoformat(obj["expires_at"].replace("Z", "+00:00")))
            now = _utc(self._clock.now())
        except (AttributeError, TypeError, ValueError):
            raise UniversalError("the envelope timestamps are invalid") from None
        if expires <= issued or expires - issued > self._max_age:
            raise UniversalError("the envelope validity period is invalid")
        if issued > now + self._future_skew or expires <= now or now - issued > self._max_age:
            raise UniversalError("the envelope is outside the accepted freshness window")
        if not self._replay.claim_once(obj["message_id"], expires, now):
            raise UniversalError("the envelope has already been processed")
        return Envelope(obj["message_id"], issued, expires, obj["payload"], obj["key_id"])


__all__ = ["MAX_ENVELOPE_BYTES", "Envelope", "EnvelopeCodec", "MemoryReplayStore", "ReplayStore", "UniversalError"]
