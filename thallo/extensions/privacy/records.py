"""The tables this package adds (migration 0056). All three are insert-only.

None of them holds a name, an address or a number. A data subject is kept as `subject_sha256` only.
"""
from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, Field, model_validator

from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow

SHA = r"^[0-9a-f]{64}$"
MIN_DAYS, MAX_DAYS = 30, 3650


class SubjectKind(StrEnum):
    EMAIL = "email"
    PHONE = "phone"


class DataKind(StrEnum):
    """What a retention period applies to. See `retention.py` for what counts as expired for each."""

    LEAD = "lead"
    MESSAGE = "message"
    ENGAGE_ITEM = "engage_item"
    NEWSLETTER_SUBSCRIBER = "newsletter_subscriber"


class Origin(StrEnum):
    REQUEST = "request"
    RETENTION = "retention"


class ErasureRequest(TenantRow):
    """A person asked for a data subject's records to be erased. Pending until an erasure_log row names it."""

    __table__ = "erasure_request"
    subject_kind: SubjectKind
    subject_sha256: str = Field(pattern=SHA)
    preview_sha256: str = Field(pattern=SHA)  # the exact rows the approver is shown
    counts: dict[str, int]
    requested_by: Id
    requested_at: AwareDatetime


class ErasureLog(TenantRow):
    """Proof that rows were pseudonymised: which kind of subject (by hash), how many rows in which tables."""

    __table__ = "erasure_log"
    __unique__ = (("tenant_id", "request_id"),)
    origin: Origin
    request_id: Id | None = None
    subject_kind: SubjectKind | None = None
    subject_sha256: str | None = Field(default=None, pattern=SHA)
    data_kind: DataKind | None = None
    counts: dict[str, int]
    content_sha256: str = Field(pattern=SHA)
    approved_by: Id | None = None  # a person for a request; None for the retention job
    erased_at: AwareDatetime

    @model_validator(mode="after")
    def _shape(self) -> ErasureLog:
        if self.origin is Origin.REQUEST:
            ok = all(v is not None for v in (self.request_id, self.subject_kind, self.subject_sha256,
                                             self.approved_by)) and self.data_kind is None
        else:
            ok = self.data_kind is not None and all(v is None for v in (self.request_id, self.subject_kind,
                                                                         self.subject_sha256, self.approved_by))
        if not ok:
            raise ValueError("an erasure log row is either a person's approved request or a retention run")
        return self


class RetentionPolicy(TenantRow):
    """How long one kind of personal data is kept. The newest row for a kind is in force."""

    __table__ = "retention_policy"
    data_kind: DataKind
    days: int = Field(strict=True, ge=MIN_DAYS, le=MAX_DAYS)
    set_by: Id
    set_at: AwareDatetime
