# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Shared by the Meta, Google Ads and LinkedIn ads providers.

Live only with the operator's `THALLO_ADS_LIVE=1` in the environment (never a setting) and a token in
the vault; otherwise `estimate()` raises `ProviderUnavailable` and the chain falls to the manual
checklist. Hosts are constants; a setting is an account id, never a host or a path. No provider has a
call that enables anything: the only status value any of them writes is paused.

All endpoint shapes are from memory and NOT checked against a live account or current docs. Fixtures
are hand-written. Check the official docs before setting THALLO_ADS_LIVE.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from thallo.connections.errors import ConnectionsError, InvalidConnection, ProviderUnavailable
from thallo.connections.registry import ProviderContext
from thallo.connections.secret import Secret
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.contracts.testing.mocks import MockProvider
from thallo.providers.publishing.postiz_base import PostizTransport, RawCall, TransportError
from thallo.providers.text.base import Auth, pinned_connection

LIVE_ENV = "THALLO_ADS_LIVE"
CENT_CURRENCIES = frozenset({"EUR", "USD", "GBP", "INR", "CHF", "AUD", "CAD", "SEK", "NOK", "DKK", "PLN", "SGD"})
ID = re.compile(r"[0-9]{1,24}", re.A)


class AdsFailed(ConnectionsError):
    pass


class BaseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    account_id: str = Field(pattern=r"^[0-9]{1,24}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="The ad account's currency")


class _Conn:
    """Adds fixed headers at the last moment, after the pinned connection is open."""

    def __init__(self, inner: Any, headers: Mapping[str, str | Secret]) -> None:
        self.inner, self.extra = inner, headers

    def request(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> None:
        extra = {k: v.reveal() if isinstance(v, Secret) else v for k, v in self.extra.items()}
        if any("\r" in v or "\n" in v for v in extra.values()):
            raise ValueError("header not allowed")
        self.inner.request(method, path, body=body, headers={**(headers or {}), **extra})

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class AdsProvider:
    capability: ClassVar[Capability] = Capability.ADS
    name: ClassVar[str]
    mode: ClassVar[ConnectionMode] = ConnectionMode.HOSTED
    settings_model: ClassVar[type[BaseSettings]] = BaseSettings
    actions: ClassVar[frozenset[c.AdsAction]]

    def __init__(self, ctx: ProviderContext, *, transport: Any = None,
                 environ: Mapping[str, str] | None = None) -> None:
        self.ctx, self.clock, self.transport, self.environ = ctx, ctx.clock, transport, environ

    @property
    def settings(self) -> Any:
        return self.settings_model.model_validate(self.ctx.connection.settings)

    def _live(self) -> bool:
        return (os.environ if self.environ is None else self.environ).get(LIVE_ENV) == "1"

    def _problem(self) -> str | None:
        if self.ctx.connection.secret_ref is None or self.ctx.vault is None:
            return "no token is stored for this connection"
        try:
            _ = self.settings
        except ValueError:
            return "the account settings are missing"
        return None

    def describe(self) -> c.ProviderInfo:
        return c.ProviderInfo(capability=self.capability, name=self.name, mode=self.mode,
                              limits={"configured": self._problem() is None, "live": self._live(),
                                      "can_enable": False}, licence_note="the client's own ad account and its terms",
                              sends_externally=True)

    def health(self) -> c.Health:
        detail = self._problem() or (None if self._live() else "live ads calls are off: use the checklist")
        return c.Health(connected=detail is None, checked_at=self.clock.now(), detail=detail)

    def estimate(self, request: c.Request) -> c.Estimate:
        c.check_request(self, request)  # type: ignore[arg-type]
        assert isinstance(request, c.AdsRequest)
        if request.tenant_id != self.ctx.tenant_id:
            raise InvalidConnection("this connection belongs to another tenant")
        if request.platform != self.name:
            raise ProviderUnavailable(f"this connection serves {self.name} only")
        if request.action not in self.actions:
            raise ProviderUnavailable(f"{self.name} does this step through the checklist")
        if (p := self._problem()) is not None:
            raise ProviderUnavailable(f"{self.name} is not configured: {p}")
        if not self._live():
            raise ProviderUnavailable("live ads calls are off; the manual checklist is used")
        if request.action in (c.AdsAction.PAUSE, c.AdsAction.APPLY_SIGNED, c.AdsAction.PULL_SPEND):
            if not ID.fullmatch(request.campaign_external_id or ""):
                raise ProviderUnavailable("the campaign has no id this platform understands")
        if request.action is c.AdsAction.APPLY_SIGNED:
            cur = self.settings.currency
            if request.currency != cur or cur not in CENT_CURRENCIES:
                raise ProviderUnavailable("the signed currency is not the ad account's currency")
            if not request.to_daily or request.to_daily != round(request.to_daily, 2):
                raise ProviderUnavailable("this amount is set by hand")
        return c.Estimate(cost_eur=Decimal(0), seconds=2.0)

    # ------------------------------------------------------------------ the wire
    def _token(self) -> Secret:
        secret = self.ctx.secret()
        if not secret:
            raise AdsFailed("the vault returned no token for this connection")
        return secret

    def _headers(self) -> dict[str, str | Secret]:
        return {}

    def _call(self, method: str, url: str, body: Any = None) -> Any:
        headers = self._headers()
        transport = self.transport or PostizTransport(
            connect=lambda *a: _Conn(pinned_connection(*a), headers))  # type: ignore[arg-type,return-value]
        raw = None if body is None else json.dumps(body, sort_keys=True).encode()
        try:
            reply = transport(RawCall(method, url, raw, "application/json" if raw else None,
                                      Auth("authorization", self._token(), "Bearer ")))
        except TransportError as exc:
            raise AdsFailed(f"{self.name}: {'may have been received' if exc.reached else 'not sent'}") from None
        if not 200 <= reply.status < 300:
            raise AdsFailed(f"{self.name} answered HTTP {reply.status // 100}xx")
        return reply.body

    def run(self, request: c.Request) -> c.RunResult:
        est = self.estimate(request)
        c.check_cap(est, request)
        assert isinstance(request, c.AdsRequest)
        match request.action:
            case c.AdsAction.CREATE_PAUSED:
                out = self.create_paused(request)
            case c.AdsAction.PAUSE:
                out = self.pause(request)
            case c.AdsAction.APPLY_SIGNED:
                out = self.apply_signed(request)
            case c.AdsAction.PULL_SPEND:
                out = self.pull_spend(request)
            case c.AdsAction.UPLOAD_OUTCOMES:
                out = self.upload(request)
        return c.RunResult(output=out, cost_eur=est.cost_eur,
                           provenance=c.Provenance(made_by="provider", provider=self.name, mode=self.mode,
                                                   made_at=self.clock.now()))

    def mock(self) -> MockProvider:
        return MockProvider(self.capability, self.clock, name=f"mock-{self.name}")

    def create_paused(self, r: c.AdsRequest) -> c.AdsResult:
        raise ProviderUnavailable("created by hand")

    def pause(self, r: c.AdsRequest) -> c.AdsResult:
        raise NotImplementedError

    def apply_signed(self, r: c.AdsRequest) -> c.AdsResult:
        raise NotImplementedError

    def pull_spend(self, r: c.AdsRequest) -> c.AdsResult:
        raise NotImplementedError

    def upload(self, r: c.AdsRequest) -> c.AdsResult:
        raise NotImplementedError

    # ------------------------------------------------------------------ helpers
    def spend_row(self, r: c.AdsRequest, day: Any, spend: Any, impressions: Any, clicks: Any) -> dict[str, Any]:
        return {"date": day, "campaign_id": r.campaign_external_id, "currency": self.settings.currency,
                "spend": spend, "impressions": impressions, "clicks": clicks}

    @staticmethod
    def events(r: c.AdsRequest) -> list[dict[str, Any]]:
        ev = r.payload.get("events")
        if not isinstance(ev, list) or not ev:
            raise AdsFailed("no outcomes to upload")
        for e in ev:
            for k in ("email_sha256", "phone_sha256"):
                if e.get(k) is not None and not re.fullmatch(r"[0-9a-f]{64}", str(e[k])):
                    raise AdsFailed("contact details must be hashed before they reach a provider")
        return ev


def rows_of(body: Any, key: str) -> list[dict[str, Any]]:
    rows = body.get(key) if isinstance(body, dict) else None
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        raise AdsFailed("the platform's answer was not understood")
    return rows


__all__ = ["AdsFailed", "AdsProvider", "BaseSettings", "ID", "LIVE_ENV", "rows_of"]
