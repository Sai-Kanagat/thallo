# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The tables this package adds (migration 0050).

- `counterfactual_run`: one finished simulation about a public company, built only from public pages
  dated before a cut-off. Insert-only. It holds structure (claim spans, plan slots, week pieces) and no
  outside text: every quote is read back from the evidence rows.
- `counterfactual_evidence`: one kept public page. Its address and text are outside text and live only in
  `untrusted_data`. Insert-only.
- `counterfactual_link`: a private link to a run. Only its hash is stored, it expires, and it can be
  revoked (the one change the table allows).

A refused run (thin evidence) writes none of these.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import AwareDatetime, Field, model_validator

from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow, fk

HOST = r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
LABEL_START = "SIMULATION."


def make_label(host: str, cut_off: date) -> str:
    return (f"{LABEL_START} A guess built only from public pages dated before {cut_off.isoformat()}. "
            f"{host} did not write, approve or receive it and nothing here was sent. "
            f"It is not a statement about {host}.")


class CounterfactualRun(TenantRow):
    __table__ = "counterfactual_run"
    subject_host: str = Field(pattern=HOST, max_length=253)
    cut_off: date
    research_mode: str = Field(pattern=r"^(manual|mock|hosted|local)$")
    evidence_kept: int = Field(ge=1)
    evidence_dropped: dict[str, int] = Field(default_factory=dict)  # reason -> count, never the text
    claims: list[dict[str, Any]] = Field(min_length=1, max_length=12)  # n, evidence_id, start, end, quote_sha256, as_of
    plan: list[dict[str, Any]] = Field(min_length=1, max_length=7)  # day, stage, claim
    week: list[dict[str, Any]] = Field(min_length=1, max_length=7)  # day, stage, claim, headline
    untrusted_data: dict[str, str] = Field(default_factory=dict)  # a text model's hooks (outside text)
    label: str
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _label_names_the_cut_off(self) -> CounterfactualRun:
        if self.label != make_label(self.subject_host, self.cut_off):
            raise ValueError("the label must be the simulation label for this host and cut-off")
        return self


class CounterfactualEvidence(TenantRow):
    __table__ = "counterfactual_evidence"
    __unique__ = (("tenant_id", "run_id", "seq"),)
    run_id: Id = fk("counterfactual_run")
    seq: int = Field(ge=1)
    host: str = Field(pattern=HOST, max_length=253)
    published_on: date
    fetched_at: AwareDatetime
    text_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    untrusted_data: dict[str, str]  # url, text: outside text


class CounterfactualLink(TenantRow):
    """No raw link is stored. The person who issues it sees it once."""

    __table__ = "counterfactual_link"
    __unique__ = (("tenant_id", "link_hash"),)
    run_id: Id = fk("counterfactual_run")
    link_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")  # what the person checked before issuing
    issued_by: Id = fk("app_user")
    expires_at: AwareDatetime
    revoked_at: AwareDatetime | None = None
    revoked_by: Id | None = fk("app_user", default=None)


__all__ = ["HOST", "LABEL_START", "CounterfactualEvidence", "CounterfactualLink", "CounterfactualRun", "make_label"]
