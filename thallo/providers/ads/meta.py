# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Meta Marketing API. Shapes from memory, unverified (see base.py).
  POST /act_{account}/campaigns   always status PAUSED, no budget
  POST /{campaign}                daily_budget in cents (signed only), or status PAUSED
  GET  /{campaign}/insights       spend per day
  POST /{dataset}/events          hashed offline outcomes
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from thallo.connections.registry import ProviderContext, ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.providers.ads.base import ID, AdsFailed, AdsProvider, BaseSettings, rows_of

BASE = "https://graph.facebook.com/v21.0"
EVENT = {"qualified": "QualifiedLead", "booked": "Schedule", "won": "Purchase"}


class MetaSettings(BaseSettings):
    dataset_id: str | None = Field(default=None, pattern=r"^[0-9]{1,24}$")


class MetaAds(AdsProvider):
    name = "meta"
    settings_model = MetaSettings
    actions = frozenset(c.AdsAction)

    def create_paused(self, r: c.AdsRequest) -> c.AdsResult:
        body = self._call("POST", f"{BASE}/act_{self.settings.account_id}/campaigns", {
            "name": str(r.payload.get("name") or "")[:120], "objective": "OUTCOME_LEADS", "status": "PAUSED",
            "special_ad_categories": []})
        ext = body.get("id") if isinstance(body, dict) else None
        if not isinstance(ext, str) or not ID.fullmatch(ext):
            raise AdsFailed("Meta returned no campaign id; check the account before trying again")
        return c.AdsResult(status="created_paused", rows=({"campaign_external_id": ext},))

    def _ok(self, body: Any) -> None:
        if not isinstance(body, dict) or body.get("success") is not True:
            raise AdsFailed("Meta did not confirm the change")

    def pause(self, r: c.AdsRequest) -> c.AdsResult:
        self._ok(self._call("POST", f"{BASE}/{r.campaign_external_id}", {"status": "PAUSED"}))
        return c.AdsResult(status="paused")

    def apply_signed(self, r: c.AdsRequest) -> c.AdsResult:
        assert r.to_daily is not None
        self._ok(self._call("POST", f"{BASE}/{r.campaign_external_id}", {"daily_budget": int(r.to_daily * 100)}))
        return c.AdsResult(status="applied")

    def pull_spend(self, r: c.AdsRequest) -> c.AdsResult:
        body = self._call("GET", f"{BASE}/{r.campaign_external_id}/insights?fields=spend,impressions,clicks,"
                                 "account_currency&time_increment=1&date_preset=last_30d&limit=100")
        rows = rows_of(body, "data")
        if any(x.get("account_currency") != self.settings.currency for x in rows):
            raise AdsFailed("the ad account's currency is not the one in settings")
        if (body.get("paging") or {}).get("next"):
            raise AdsFailed("more pages than expected; import the CSV")
        return c.AdsResult(status="pulled", rows=tuple(
            self.spend_row(r, x.get("date_start"), x.get("spend"), x.get("impressions"), x.get("clicks"))
            for x in rows))

    def upload(self, r: c.AdsRequest) -> c.AdsResult:
        if self.settings.dataset_id is None:
            raise AdsFailed("no dataset id in settings; nothing was sent")
        data = []
        for e in self.events(r):
            user = {k: [e[f]] for k, f in (("em", "email_sha256"),) if e.get(f)}
            # Meta hashes phones as digits without "+"; ours are hashed with "+", so only email is sent.
            if not user:
                continue
            row: dict[str, Any] = {"event_name": EVENT[e["kind"]], "event_id": e["event_id"],
                                   "event_time": int(datetime.fromisoformat(e["at"]).timestamp()),
                                   "action_source": "system_generated", "user_data": user}
            if e.get("value") is not None:
                row["custom_data"] = {"value": e["value"], "currency": e["currency"]}
            data.append(row)
        if not data:
            raise AdsFailed("no outcome had a hashed email; nothing was sent")
        body = self._call("POST", f"{BASE}/{self.settings.dataset_id}/events", {"data": data})
        if not isinstance(body, dict) or body.get("events_received") != len(data):
            raise AdsFailed("Meta did not confirm every outcome")
        return c.AdsResult(status="uploaded", rows=({"received": len(data)},))


def create(ctx: ProviderContext, transport: Any = None, environ: Any = None) -> MetaAds:
    return MetaAds(ctx, transport=transport, environ=environ)


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.ADS, "meta", ConnectionMode.HOSTED, create, settings_schema=MetaSettings)
