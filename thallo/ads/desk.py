# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The ads desk: campaigns registered paused, proposals, signatures, a change checklist and two rules.

What money can do here:
  - `_settle_apply` is the only place a campaign or ad becomes ACTIVE or a budget changes upward. It
    needs a live human, the signed proposal and the value that person read on the platform.
  - `begin_apply` is the only place that builds APPLY_SIGNED. It proves the signature again.
  - No provider call enables anything. Switching a campaign on is a step a person takes on the platform.
  - The rules may pause unasked (pacing). The stopping rule only proposes a pause.

External calls happen between two transactions: `begin_*` commits an open `ad_change`, the caller runs
the request, `finish` records what came back. A crash in between leaves an open checklist, and a person
checks the platform. Every writer appends to the audit chain first, which serialises writers per tenant.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from thallo.ads import csvio, rules, signing
from thallo.ads.records import AdChange, AdSpendImport, ChangeKind, ChangeStatus, Platform
from thallo.contracts import connection as c
from thallo.contracts.actors import Actor, ActorRef, HumanActor, SessionVerifier, SystemActor, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import CampaignRole, Capability, ConnectionMode, HumanOnlyAction
from thallo.contracts.ids import new_id
from thallo.contracts.models import (
    Ad,
    Approval,
    AppUser,
    Asset,
    Booking,
    Brief,
    Bundle,
    Campaign,
    Forecast,
    ForecastScore,
    Lead,
    Publication,
    SpendProposal,
    SpendSnapshot,
    Tenant,
    Touch,
    Variant,
)
from thallo.contracts.states import AD, SPEND_PROPOSAL, AdState, SpendProposalState, VariantState
from thallo.gate.approvals import approver_problem
from thallo.gate.decision import check_publish
from thallo.gate.signing import GateSigner
from thallo.growth.service import active_model
from thallo.leads.desk import _clean_text

SYSTEM = SystemActor(id="ads-desk")
PROPOSAL_TTL = timedelta(days=7)
MAX_DAILY = Decimal("100000")
_EXT = re.compile(r"[A-Za-z0-9_:-]{1,64}", re.A)
PS = SpendProposalState
_LIVE = frozenset({PS.PROPOSED, PS.SIGNED, PS.APPLIED, PS.APPLY_FAILED})


class AdsError(Exception):
    """A refusal a person can read. `code` is stable for the API."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def clean(value: str, cap: int) -> str:
    return _clean_text(value, cap) or ""


@dataclass
class AdsDesk:
    tx: Any
    tenant_id: str
    clock: Clock
    signer: GateSigner | None = None

    # ------------------------------------------------------------------ reading
    def tenant(self) -> Tenant:
        t = self.tx.get(Tenant, self.tenant_id) or self.tx.gate.get_tenant(self.tenant_id)
        if t is None:
            raise AdsError("not_found", "not found")
        return t

    def _get(self, model: type, row_id: str) -> Any:
        row = self.tx.get(model, row_id)
        if row is None:
            raise AdsError("not_found", "not found")
        return row

    def open_change(self, campaign_id: str) -> AdChange | None:
        return next(iter(self.tx.list_all(AdChange, campaign_id=campaign_id, status=ChangeStatus.OPEN)), None)

    def history(self, campaign_id: str) -> list[tuple[datetime, Decimal]]:
        return [(x.closed_at, x.live_daily) for x in self.tx.list_all(AdChange, campaign_id=campaign_id)
                if x.kind is ChangeKind.APPLY_SIGNED and x.status is ChangeStatus.DONE
                and x.closed_at is not None and x.live_daily is not None]

    def allowable(self) -> Decimal | None:
        m = active_model(self.tx)
        return m.allowable_cost_eur if m else None

    def spend(self, campaign_id: str) -> list[SpendSnapshot]:
        return [s for s in self.tx.list_all(SpendSnapshot, campaign_id=campaign_id) if s.ad_id is None]

    def tracked(self, campaign_id: str) -> tuple[int, int]:
        """(tracked touches, distinct leads with a booking) traced to this campaign's ads."""
        ads = {a.id for a in self.tx.list_all(Ad, campaign_id=campaign_id)}
        touches = {t.id for t in self.tx.list_all(Touch) if t.ad_id in ads}
        leads = {x.id for x in self.tx.list_all(Lead) if {x.first_touch_id, x.last_touch_id} & touches}
        return len(touches), len({b.lead_id for b in self.tx.list_all(Booking) if b.lead_id in leads})

    def content_hash(self, p: SpendProposal) -> str:
        campaign = self._get(Campaign, p.campaign_id)
        ad = self._get(Ad, p.ad_id) if p.ad_id else None
        variant = self.tx.get(Variant, ad.variant_id) if ad and ad.variant_id else None
        return signing.proposal_hash(p, campaign, self.tenant().currency, ad, variant)

    # ------------------------------------------------------------------ guards
    def _log(self, actor: Actor, action: str, kind: str | None = None, subject: str | None = None,
             payload: dict[str, Any] | None = None) -> None:
        self.tx.audit.append(self.tenant_id, ActorRef.of(actor), action, subject_kind=kind, subject_id=subject,
                             payload=payload)

    def _human(self, actor: Actor, verifier: SessionVerifier, action: HumanOnlyAction) -> HumanActor:
        human = require_human(actor, action, verifier=verifier, tenant_id=self.tenant_id)
        if problem := approver_problem(self.tx.get(AppUser, human.id), human.id, self.tenant_id):
            raise AdsError("forbidden", problem)
        return human

    def _not_paused(self) -> None:
        if self.tx.gate.system_paused() or self.tenant().paused:
            raise AdsError("paused", "everything is paused for this business; only pausing ads is possible")

    def _ext(self, value: str) -> str:
        value = value.strip()
        if not _EXT.fullmatch(value):
            raise AdsError("bad_id", "that is not an id from the ad platform")
        return value

    def _free_ext(self, campaign: Campaign, ext: str) -> str:
        ext = self._ext(ext)
        if any(x.external_id == ext and x.id != campaign.id
               for x in self.tx.list_all(Campaign, platform=campaign.platform)):
            raise AdsError("duplicate", "another campaign already has that id")
        return ext

    def _new_change(self, campaign: Campaign, kind: ChangeKind, reason: str, steps: list[str], *,
                    ad_id: str | None = None, proposal_id: str | None = None, attempt: int = 1) -> AdChange:
        if self.open_change(campaign.id) is not None:
            raise AdsError("busy", "finish the open checklist for this campaign first")
        x = AdChange(id=new_id(self.clock), created_at=self.clock.now(), tenant_id=self.tenant_id,
                     campaign_id=campaign.id, ad_id=ad_id, spend_proposal_id=proposal_id, kind=kind,
                     reason=reason[:300], steps=steps, attempt=attempt)
        self.tx.insert(x)
        return x

    def _request(self, x: AdChange, action: c.AdsAction, campaign: Campaign, **extra: Any) -> c.AdsRequest:
        return c.AdsRequest(tenant_id=self.tenant_id, idempotency_key=f"ad-change:{x.id}", action=action,
                            platform=campaign.platform, campaign_external_id=campaign.external_id, **extra)

    # ------------------------------------------------------------------ campaigns and ads, always paused
    def begin_campaign(self, *, platform: Platform, name: str, role: CampaignRole, external_id: str | None,
                       actor: Actor, verifier: SessionVerifier) -> tuple[AdChange, c.AdsRequest | None]:
        human = self._human(actor, verifier, HumanOnlyAction.NEW_CAMPAIGN_OR_AUDIENCE)
        self._log(human, "ads.campaign_added")
        self._not_paused()
        name = clean(name, 120)
        if not name:
            raise AdsError("bad_name", "name the campaign")
        campaign = Campaign(id=new_id(self.clock), created_at=self.clock.now(), tenant_id=self.tenant_id,
                            platform=platform.value, name=name, role=role)
        if external_id:
            campaign = campaign.model_copy(update={"external_id": self._free_ext(campaign, external_id)})
        self.tx.insert(campaign)
        if external_id:
            x = self._new_change(campaign, ChangeKind.CREATE_PAUSED, "Existing campaign added", [
                "Open the campaign on the platform.", "Pause it if it is running. It stays paused until a "
                "budget is signed here."])
            return x, None
        x = self._new_change(campaign, ChangeKind.CREATE_PAUSED, "New campaign", [
            "Create the campaign on the platform with this exact name.", "Leave it paused.",
            "Copy its id back here."])
        return x, self._request(x, c.AdsAction.CREATE_PAUSED, campaign, payload={"name": name, "role": role.value})

    def creative_problem(self, campaign: Campaign, variant: Variant) -> str | None:
        """Only approved or published work may be promoted; a boost needs a piece that beat its forecast."""
        bundle = self.tx.get(Bundle, variant.bundle_id)
        published = any(p.sent_at and p.readback_ok and p.variant_id == variant.id
                        for p in self.tx.list_all(Publication)) and variant.state in (
                            VariantState.PUBLISHED, VariantState.READ_BACK_OK)
        if not published:
            approvals = [a for a in self.tx.list_all(Approval, subject_id=variant.bundle_id) if a.voided_at is None]
            if bundle is None or not any(
                    check_publish(self.tx.gate, tenant_id=self.tenant_id, bundle_id=bundle.id, variant_id=variant.id,
                                  approval_id=a.id, clock=self.clock, signer=self.signer).allowed for a in approvals):
                return "this piece is not approved as it stands now"
        if campaign.role is CampaignRole.BOOST:
            asset = self.tx.get(Asset, bundle.asset_id) if bundle else None
            brief = self.tx.get(Brief, asset.brief_id) if asset else None
            forecasts = {f.id for f in self.tx.list_all(Forecast) if brief and f.brief_id == brief.id}
            if not any(s.forecast_id in forecasts and s.beat_baseline for s in self.tx.list_all(ForecastScore)):
                return "only a piece that beat its sealed forecast may be boosted"
        return None

    def begin_ad(self, campaign_id: str, variant_id: str, *, actor: Actor, verifier: SessionVerifier) -> AdChange:
        human = self._human(actor, verifier, HumanOnlyAction.NEW_CAMPAIGN_OR_AUDIENCE)
        self._log(human, "ads.ad_added", "campaign", campaign_id)
        self._not_paused()
        campaign, variant = self._get(Campaign, campaign_id), self._get(Variant, variant_id)
        if problem := self.creative_problem(campaign, variant):
            raise AdsError("not_approved", problem)
        if self.open_change(campaign.id) is not None:
            raise AdsError("busy", "finish the open checklist for this campaign first")
        ad = Ad(id=new_id(self.clock), created_at=self.clock.now(), tenant_id=self.tenant_id, campaign_id=campaign.id,
                variant_id=variant.id, platform=campaign.platform)
        self.tx.insert(ad)
        return self._new_change(campaign, ChangeKind.CREATE_AD, "New ad from an approved piece", [
            "Create the ad on the platform using exactly the approved piece.", "Leave the ad paused.",
            "Copy its id back here."], ad_id=ad.id)

    # ------------------------------------------------------------------ proposals
    def propose(self, campaign_id: str, to_daily: Decimal, reason: str, *, actor: Actor, ad_id: str | None = None,
                rule: str = "person", window: str | None = None) -> SpendProposal:
        self._log(actor, "ads.proposed", "campaign", campaign_id)
        campaign = self._get(Campaign, campaign_id)
        if not to_daily.is_finite() or to_daily < 0 or to_daily > MAX_DAILY or to_daily != round(to_daily, 2):
            raise AdsError("bad_budget", "a daily budget is between 0 and 100000, with at most two decimals")
        if not clean(reason, 300):
            raise AdsError("bad_reason", "say why")
        if ad_id is not None and self._get(Ad, ad_id).campaign_id != campaign.id:
            raise AdsError("not_found", "not found")
        if any(p.state in _LIVE for p in self.tx.list_all(SpendProposal, campaign_id=campaign.id)):
            raise AdsError("busy", "this campaign already has a proposal waiting")
        now = self.clock.now()
        p = SpendProposal(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, campaign_id=campaign.id,
                          ad_id=ad_id, from_daily=campaign.daily_budget or Decimal(0), to_daily=to_daily,
                          reason=clean(reason, 300), evidence_window=window or f"as of {now.date().isoformat()}",
                          rule_fired=rule)
        if to_daily == p.from_daily and ad_id is None:
            raise AdsError("no_change", "that is already the daily budget")
        if problem := self._money_problem(p, campaign):
            raise AdsError("over_limit", problem)
        self.tx.insert(p)
        return p

    def _money_problem(self, p: SpendProposal, campaign: Campaign) -> str | None:
        if p.from_daily != (campaign.daily_budget or Decimal(0)):
            return "the campaign's budget changed since this was proposed"
        if campaign.state is AdState.ARCHIVED:
            return "the campaign is archived"
        if p.to_daily == 0:
            return None
        others = sum((x.daily_budget or Decimal(0) for x in self.tx.list_all(Campaign)
                      if x.id != campaign.id and x.state is AdState.ACTIVE), Decimal(0))
        problem = (rules.step_problem(p.to_daily, self.history(campaign.id), self.clock.now())
                   or rules.retargeting_problem(campaign.role, p.to_daily, others))
        if problem is None and p.ad_id:
            ad = self._get(Ad, p.ad_id)
            variant = self.tx.get(Variant, ad.variant_id) if ad.variant_id else None
            problem = "the ad has no piece" if variant is None else self.creative_problem(campaign, variant)
            if problem is None and not ad.external_id:
                problem = "finish creating the ad, paused, first"
        return problem

    def _ready(self, p: SpendProposal, campaign: Campaign) -> None:
        self._not_paused()
        if not campaign.external_id:
            raise AdsError("not_ready", "the campaign has no id on the platform yet")
        if problem := self._money_problem(p, campaign):
            raise AdsError("over_limit", problem)

    def sign(self, proposal_id: str, shown_hash: str, *, actor: Actor, verifier: SessionVerifier) -> Approval:
        human = self._human(actor, verifier, HumanOnlyAction.SIGN_SPEND)
        self._log(human, "ads.sign", "spend_proposal", proposal_id)
        p = self._get(SpendProposal, proposal_id)
        self._move(p, PS.SIGNED, dry=True)
        if p.created_at + PROPOSAL_TTL <= self.clock.now():
            raise AdsError("stale", "this proposal is over a week old; propose again with current numbers")
        self._ready(p, self._get(Campaign, p.campaign_id))
        current = self.content_hash(p)
        if current != shown_hash:
            raise AdsError("changed", "the proposal changed after it was shown; read it again")
        if self.signer is None:
            raise AdsError("not_configured", "signing is switched off: no gate signing key is configured")
        a = signing.grant(self.tx, self.clock, p, current, actor=human, verifier=verifier, signer=self.signer)
        self._move(p, PS.SIGNED)
        return a

    def decline(self, proposal_id: str, *, actor: Actor, verifier: SessionVerifier) -> None:
        human = self._human(actor, verifier, HumanOnlyAction.SIGN_SPEND)
        self._log(human, "ads.declined", "spend_proposal", proposal_id)
        p = self._get(SpendProposal, proposal_id)
        if p.state in (PS.SIGNED, PS.APPLY_FAILED):  # withdrawing a signature before it is applied
            if self.open_change(p.campaign_id) is not None:
                raise AdsError("busy", "finish the open checklist for this campaign first")
            signing.void_all(self.tx, p, actor=human, reason="withdrawn by a person", now=self.clock.now())
            self._move(p, PS.EXPIRED)
        else:
            self._move(p, PS.DECLINED)

    def _move(self, p: SpendProposal, to: SpendProposalState, *, dry: bool = False) -> None:
        now = self._get(SpendProposal, p.id).state
        if not SPEND_PROPOSAL.allowed(now, to):
            raise AdsError("wrong_state", f"a {now.value} proposal cannot become {to.value}")
        if not dry:
            self.tx.update(SpendProposal, p.id, state=to)

    # ------------------------------------------------------------------ applying a signed change
    def begin_apply(self, proposal_id: str, *, actor: Actor,
                    verifier: SessionVerifier) -> tuple[AdChange, c.AdsRequest]:
        human = self._human(actor, verifier, HumanOnlyAction.SIGN_SPEND)
        self._log(human, "ads.apply_started", "spend_proposal", proposal_id)
        p = self._get(SpendProposal, proposal_id)
        if p.state not in (PS.SIGNED, PS.APPLY_FAILED):
            raise AdsError("wrong_state", "only a signed proposal can be applied")
        campaign = self._get(Campaign, p.campaign_id)
        self._ready(p, campaign)
        a, problem = signing.live_approval(self.tx, p, self.content_hash(p), now=self.clock.now(), signer=self.signer)
        if a is None:
            raise AdsError("not_signed", problem or "this proposal is not signed")
        tried = len(self.tx.list_all(AdChange, spend_proposal_id=p.id))
        if tried >= rules.MAX_APPLY_ATTEMPTS:
            raise AdsError("too_many", "this change failed three times; withdraw it and propose again")
        currency = self.tenant().currency
        if p.to_daily == 0:
            x = self._new_change(campaign, ChangeKind.APPLY_SIGNED, "Signed pause", [
                "Pause the campaign on the platform.", "Report 0 as the live daily budget."],
                proposal_id=p.id, attempt=tried + 1)
            return x, self._request(x, c.AdsAction.PAUSE, campaign)
        steps = [f"Set the daily budget to {currency} {p.to_daily:.2f}, exactly.", "Change nothing else.",
                 "Switch the campaign on yourself if it is paused."]
        if p.ad_id:
            steps.append("Switch on only the ad named in the proposal.")
        x = self._new_change(campaign, ChangeKind.APPLY_SIGNED, "Signed budget change",
                             [*steps, "Read the live daily budget and enter it here."],
                             ad_id=p.ad_id, proposal_id=p.id, attempt=tried + 1)
        return x, self._request(x, c.AdsAction.APPLY_SIGNED, campaign, spend_proposal_id=p.id, approval_id=a.id,
                                approved_content_hash=a.content_hash, to_daily=p.to_daily, currency=currency)

    def finish(self, change_id: str, served: Any | None, note: str | None = None) -> AdChange:
        """Record what a connection answered. `served` None means it failed or there was no answer."""
        self._log(SYSTEM, "ads.answer", "ad_change", change_id)
        x = self._get(AdChange, change_id)
        if x.status is not ChangeStatus.OPEN:
            return x
        if served is None or served.mode is ConnectionMode.MANUAL or served.result.status != "done":
            self.tx.update(AdChange, x.id, provider_note=(note or "a person makes this change")[:200])
            return self._get(AdChange, x.id)
        out = served.result.output
        self.tx.update(AdChange, x.id, provider=served.provider, provider_note=f"answered {str(out.status)[:40]}")
        campaign = self._get(Campaign, x.campaign_id)
        if x.kind is ChangeKind.PAUSE and out.status == "paused":
            self._settle_pause(campaign, x, None)
        elif x.kind is ChangeKind.CREATE_PAUSED and out.status == "created_paused" and campaign.external_id is None:
            ext = out.rows[0].get("campaign_external_id") if out.rows else None
            if isinstance(ext, str):
                self.tx.update(Campaign, campaign.id, external_id=self._free_ext(campaign, ext))
        elif x.kind is ChangeKind.APPLY_SIGNED and out.status in ("applied", "paused"):
            p = self._get(SpendProposal, x.spend_proposal_id)
            if SPEND_PROPOSAL.allowed(p.state, PS.APPLIED):
                self._move(p, PS.APPLIED)  # still not live here until a person reads the value back
        return self._get(AdChange, x.id)

    # ------------------------------------------------------------------ a person confirms a checklist
    def confirm(self, change_id: str, *, actor: Actor, verifier: SessionVerifier, external_id: str | None = None,
                live_daily: Decimal | None = None) -> AdChange:
        x0 = self._get(AdChange, change_id)
        kind = HumanOnlyAction.SIGN_SPEND if x0.kind is ChangeKind.APPLY_SIGNED else \
            HumanOnlyAction.NEW_CAMPAIGN_OR_AUDIENCE
        human = self._human(actor, verifier, kind)
        self._log(human, "ads.confirmed", "ad_change", change_id)
        x = self._get(AdChange, change_id)
        if x.status is not ChangeStatus.OPEN:
            raise AdsError("wrong_state", "this checklist is already closed")
        campaign = self._get(Campaign, x.campaign_id)
        if x.kind is ChangeKind.PAUSE:
            self._settle_pause(campaign, x, human.id)
        elif x.kind is ChangeKind.APPLY_SIGNED:
            if live_daily is None or not live_daily.is_finite() or live_daily < 0 or live_daily > MAX_DAILY:
                raise AdsError("need_value", "enter the live daily budget you see on the platform")
            self._settle_apply(campaign, x, human, verifier, live_daily)
        else:
            row: Any = campaign if x.kind is ChangeKind.CREATE_PAUSED else self._get(Ad, x.ad_id or "")
            if row.external_id is None:
                if not external_id:
                    raise AdsError("need_id", "enter the id from the ad platform")
                ext = self._free_ext(campaign, external_id) if row is campaign else self._ext(external_id)
                self.tx.update(type(row), row.id, external_id=ext)
            self._close(x, ChangeStatus.DONE, human.id)
        return self._get(AdChange, x.id)

    def _close(self, x: AdChange, status: ChangeStatus, by: str | None, live: Decimal | None = None) -> None:
        self.tx.update(AdChange, x.id, status=status, closed_by=by, closed_at=self.clock.now(), live_daily=live)

    def _settle_apply(self, campaign: Campaign, x: AdChange, human: HumanActor, verifier: SessionVerifier,
                      live: Decimal) -> None:
        """The only place a campaign goes active or its budget changes to a new amount."""
        require_human(human, HumanOnlyAction.SIGN_SPEND, verifier=verifier, tenant_id=self.tenant_id)
        p = self._get(SpendProposal, x.spend_proposal_id)
        _a, problem = signing.live_approval(self.tx, p, self.content_hash(p), now=self.clock.now(), signer=self.signer)
        stopped = self.tx.gate.system_paused() or self.tenant().paused
        if p.to_daily > 0:
            problem = problem or self._money_problem(p, campaign) or ("everything is paused" if stopped else None)
        if live != p.to_daily or problem:
            self._close(x, ChangeStatus.FAILED, human.id, live)
            if p.state is not PS.APPLY_FAILED:
                self._move(p, PS.APPLY_FAILED)
            if problem or live > p.to_daily:
                self._kill(p, human, "could not be verified when applied")
            if problem or live > p.to_daily:  # more than was signed may be running: pausing is always safe
                self._new_change(campaign, ChangeKind.PAUSE, "The live budget does not match a valid signature",
                                 ["Pause the campaign on the platform now."])
            return
        if p.state in (PS.SIGNED, PS.APPLY_FAILED):
            self._move(p, PS.APPLIED)
        self._move(p, PS.VERIFIED)
        self._close(x, ChangeStatus.DONE, human.id, live)
        if p.to_daily == 0:
            self._paused(campaign)
            return
        if campaign.state is not AdState.ACTIVE:
            AD.check(campaign.state, AdState.ACTIVE)
        self.tx.update(Campaign, campaign.id, state=AdState.ACTIVE, daily_budget=p.to_daily)
        if p.ad_id:
            ad = self._get(Ad, p.ad_id)
            if ad.state is not AdState.ACTIVE:
                AD.check(ad.state, AdState.ACTIVE)
                self.tx.update(Ad, ad.id, state=AdState.ACTIVE)

    def _paused(self, campaign: Campaign) -> None:
        if campaign.state is AdState.ACTIVE:
            self.tx.update(Campaign, campaign.id, state=AdState.PAUSED)
        self.tx.update(Campaign, campaign.id, daily_budget=Decimal(0))
        for ad in self.tx.list_all(Ad, campaign_id=campaign.id, state=AdState.ACTIVE):
            self.tx.update(Ad, ad.id, state=AdState.PAUSED)

    def _settle_pause(self, campaign: Campaign, x: AdChange, by: str | None) -> None:
        self._paused(campaign)
        self._close(x, ChangeStatus.DONE, by)
        for p in self.tx.list_all(SpendProposal, campaign_id=campaign.id):
            if p.state in _LIVE:  # starting again after a pause always takes a new signature
                self._kill(p, SYSTEM, "the campaign was paused")

    def _kill(self, p: SpendProposal, actor: Actor, reason: str) -> None:
        """No signature survives a pause or a failed proof."""
        signing.void_all(self.tx, p, actor=actor, reason=reason, now=self.clock.now())
        state = self._get(SpendProposal, p.id).state
        if state is PS.APPLIED:
            self._move(p, PS.APPLY_FAILED)
            state = PS.APPLY_FAILED
        if SPEND_PROPOSAL.allowed(state, PS.EXPIRED):
            self._move(p, PS.EXPIRED)

    # ------------------------------------------------------------------ pausing, the one unasked action
    def begin_pause(self, campaign_id: str, reason: str, *,
                    actor: Actor = SYSTEM) -> tuple[AdChange, c.AdsRequest | None]:
        self._log(actor, "ads.pause_started", "campaign", campaign_id, {"reason": reason[:120]})
        campaign = self._get(Campaign, campaign_id)
        for p in self.tx.list_all(SpendProposal, campaign_id=campaign.id):
            if p.state in _LIVE:
                self._kill(p, actor, "the campaign was paused")
        if (x := self.open_change(campaign.id)) is not None:
            if x.kind is ChangeKind.PAUSE:
                return x, None
            self._close(x, ChangeStatus.CANCELLED, None)
        x = self._new_change(campaign, ChangeKind.PAUSE, reason, ["Pause the campaign on the platform now."])
        return x, self._request(x, c.AdsAction.PAUSE, campaign) if campaign.external_id else None

    def check(self) -> list[tuple[AdChange, c.AdsRequest | None]]:
        """Run after every import and on request: pacing pauses, the stopping rule, stale proposals."""
        self._log(SYSTEM, "ads.checked")
        now, out = self.clock.now(), []
        allowable = self.allowable()
        for p in self.tx.list_all(SpendProposal):
            if self.open_change(p.campaign_id) is None and (
                    (p.state is PS.PROPOSED and p.created_at + PROPOSAL_TTL <= now) or
                    (p.state in (PS.SIGNED, PS.APPLY_FAILED)
                     and all(a.expires_at <= now or a.voided_at for a in self.tx.list_all(Approval, subject_id=p.id)))):
                self._kill(p, SYSTEM, "expired")
        for campaign in self.tx.list_all(Campaign):
            rows = self.spend(campaign.id)
            closed = [x.closed_at.date() for x in self.tx.list_all(AdChange, campaign_id=campaign.id)
                      if x.closed_at and x.status is ChangeStatus.DONE
                      and x.kind in (ChangeKind.APPLY_SIGNED, ChangeKind.PAUSE)]
            since = max(closed, default=date.min)
            recent = [s for s in rows if s.day >= now.date() - timedelta(days=1) and s.day > since]
            waiting = self.open_change(campaign.id)
            if any(rules.over_pace(s.spend, campaign.daily_budget) for s in recent):
                if waiting is None or waiting.kind is not ChangeKind.PAUSE:
                    out.append(self.begin_pause(campaign.id, "Spend is above 150% of the signed daily budget"))
                continue
            if campaign.state is not AdState.ACTIVE or waiting is not None:
                continue
            total = sum((s.spend for s in rows), Decimal(0))
            touches, booked = self.tracked(campaign.id)
            live = [p for p in self.tx.list_all(SpendProposal, campaign_id=campaign.id) if p.state in _LIVE]
            if rules.should_stop(total, booked, allowable) and not any(p.to_daily == 0 for p in live):
                if any(p.state is not PS.PROPOSED for p in live):
                    continue  # a person already signed a change; they finish or withdraw it first
                for p in live:
                    self._kill(p, SYSTEM, "replaced by the stopping rule")
                seen = "" if touches else " No tracked visit came from it, so check the links first."
                days = sorted(s.day for s in rows)
                self.propose(campaign.id, Decimal(0), f"Spent {total:.2f}, at least three times the allowable cost of "
                             f"{allowable:.2f}, with no booked conversation traced to it.{seen}", actor=SYSTEM,
                             rule="stop_3A", window=f"{days[0].isoformat()} to {days[-1].isoformat()}")
        return out

    # ------------------------------------------------------------------ spend in and out
    def import_spend(self, platform: Platform, rows: list[csvio.SpendRow], sha: str, source: str, *,
                     actor: Actor) -> AdSpendImport:
        """All or nothing. Never creates a campaign, never touches a budget or a state."""
        self._log(actor, "ads.spend_imported", payload={"rows": len(rows), "sha256": sha, "platform": platform.value})
        csvio.check_unique(rows)
        known = {x.external_id: x for x in self.tx.list_all(Campaign, platform=platform.value) if x.external_id}
        if any(r.campaign_external_id not in known for r in rows):
            raise AdsError("unknown_campaign", "the file names a campaign that is not added here for this platform")
        existing: dict[tuple[str, date], SpendSnapshot] = {}
        for cid in {known[r.campaign_external_id].id for r in rows}:
            existing |= {(cid, s.day): s for s in self.spend(cid)}
        now, added, corrected = self.clock.now(), 0, 0
        for r in rows:
            cid = known[r.campaign_external_id].id
            old = existing.get((cid, r.day))
            if old is None:
                self.tx.insert(SpendSnapshot(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
                                             campaign_id=cid, day=r.day, spend=r.spend, impressions=r.impressions,
                                             clicks=r.clicks, pulled_at=now))
                added += 1
            elif (old.spend, old.impressions, old.clicks) != (r.spend, r.impressions, r.clicks):
                self.tx.update(SpendSnapshot, old.id, spend=r.spend, impressions=r.impressions, clicks=r.clicks,
                               pulled_at=now)
                corrected += 1
        rec = AdSpendImport(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, platform=platform,
                            source=source, content_sha256=sha, row_count=len(rows), added=added, corrected=corrected,
                            imported_by=actor.id)
        self.tx.insert(rec)
        return rec

    def export_csv(self) -> str:
        names = {x.id: x for x in self.tx.list_all(Campaign)}
        cur = self.tenant().currency
        rows = [[s.day.isoformat(), names[s.campaign_id].external_id, names[s.campaign_id].name,
                 names[s.campaign_id].platform, cur, f"{s.spend:.2f}", s.impressions, s.clicks]
                for s in sorted(self.tx.list_all(SpendSnapshot), key=lambda s: (s.day, s.id))
                if s.ad_id is None]
        return csvio.write_csv(["date", "campaign_id", "campaign", "platform", "currency", "spend", "impressions",
                                "clicks"], rows)


def run_request(registry: Any, tenant_id: str, request: c.AdsRequest) -> tuple[Any | None, str | None]:
    """Run between transactions. Any failure falls to the person's checklist, and says so."""
    registry.ensure_manual(tenant_id, Capability.ADS)
    try:
        return registry.run(tenant_id, request), None
    except Exception:  # noqa: BLE001 - whatever broke, a person takes over; the cause may quote a secret
        return None, "the connection failed and may have reached the platform; check there first"


Runner = Callable[[c.AdsRequest], tuple[Any | None, str | None]]

__all__ = ["SYSTEM", "AdsDesk", "AdsError", "Runner", "run_request"]
