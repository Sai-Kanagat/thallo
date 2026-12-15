"""Holdout experiments (WP-34) and counterfactual simulations (WP-31) for signed-in people.

  GET  /api/holdouts                                  experiments for this client
  POST /api/holdouts                                  start one (planners)
  POST /api/holdouts/{experiment_id}/observations     record one unit's numbers (planners)
  GET  /api/holdouts/{experiment_id}/report           lift with its interval, or not_enough_data
  GET  /api/counterfactuals/{run_id}                  read a simulation
  POST /api/counterfactuals/{run_id}/links            issue a private link (a person in a live session)
  POST /api/counterfactuals/links/{link_id}/revoke    revoke it

Opening a private link without signing in needs a cross-client lookup and is not served here yet.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from api.context import PLAN_READERS, PLANNERS, REVIEWERS, member, services
from api.errors import ApiError, not_found
from thallo.contracts.actors import HumanOnlyViolation
from thallo.contracts.ids import is_id
from thallo.extensions.counterfactual.service import CounterfactualError, Counterfactuals
from thallo.extensions.holdout.records import HoldoutExperiment, Mode
from thallo.extensions.holdout.service import HoldoutError, Holdouts

router = APIRouter()

_STATUS = {"not_found": 404, "not_allowed": 403, "stale": 409, "duplicate": 409, "contaminated": 409}


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HoldoutBody(_Body):
    campaign_id: str
    mode: Mode
    units: list[str] = Field(min_length=2, max_length=500)
    start_day: date
    end_day: date
    seed: int = Field(ge=0, le=2**31 - 1)
    spend_floor: Decimal | None = Field(default=None, ge=0, le=10_000_000)
    min_units: int | None = Field(default=None, ge=3, le=250)


class ObservationBody(_Body):
    unit_key: str = Field(min_length=1, max_length=40)
    spend: Decimal = Field(ge=0, le=10_000_000)
    outcomes: Decimal = Field(ge=0, le=10_000_000)


class LinkBody(_Body):
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    ttl_hours: int | None = None


def _id(value: str) -> str:
    if not is_id(value):
        raise not_found()
    return value


def _run(request: Request, roles: Any, fn: Any, *, unsafe: bool) -> Any:
    ctx = member(request, roles, unsafe=unsafe)
    svc = services(request)
    try:
        with svc.backend.tenant(ctx.tenant_id) as tx:
            return fn(tx, ctx, svc)
    except (HoldoutError, CounterfactualError) as exc:
        if exc.code == "not_found":
            raise not_found() from None
        raise ApiError(_STATUS.get(exc.code, 422), exc.code, str(exc)[:300]) from None
    except HumanOnlyViolation:
        raise ApiError(403, "human_only", "only a person in a live session can do this") from None


def _experiment(e: HoldoutExperiment) -> dict:
    arms = list(e.assignment.values())
    return {"id": e.id, "campaign_id": e.campaign_id, "mode": e.mode.value, "start_day": e.start_day.isoformat(),
            "end_day": e.end_day.isoformat(), "spend_floor": f"{e.spend_floor:.2f}", "min_units": e.min_units,
            "seed": e.seed, "assignment": e.assignment, "holdout_units": arms.count("holdout"),
            "exposed_units": arms.count("exposed"), "created_at": e.created_at.isoformat()}


@router.get("/api/holdouts")
def list_holdouts(request: Request) -> dict:
    return _run(request, PLAN_READERS, lambda tx, ctx, svc: {"experiments": [
        _experiment(e) for e in sorted(tx.list_all(HoldoutExperiment), key=lambda e: e.created_at, reverse=True)]},
        unsafe=False)


@router.post("/api/holdouts")
def create_holdout(body: HoldoutBody, request: Request) -> dict:
    def go(tx: Any, ctx: Any, svc: Any) -> dict:
        extra: dict[str, Any] = {}
        if body.spend_floor is not None:
            extra["spend_floor"] = body.spend_floor
        if body.min_units is not None:
            extra["min_units"] = body.min_units
        return _experiment(Holdouts(tx, ctx.tenant_id, svc.clock).create(
            campaign_id=_id(body.campaign_id), mode=body.mode, units=body.units, start_day=body.start_day,
            end_day=body.end_day, seed=body.seed, created_by=ctx.user.id, **extra))
    return _run(request, PLANNERS, go, unsafe=True)


@router.post("/api/holdouts/{experiment_id}/observations")
def observe(experiment_id: str, body: ObservationBody, request: Request) -> dict:
    def go(tx: Any, ctx: Any, svc: Any) -> dict:
        o = Holdouts(tx, ctx.tenant_id, svc.clock).observe(
            _id(experiment_id), unit_key=body.unit_key, spend=body.spend, outcomes=body.outcomes,
            recorded_by=ctx.user.id)
        return {"id": o.id, "unit_key": o.unit_key, "spend": f"{o.spend:.2f}", "outcomes": str(o.outcomes)}
    return _run(request, PLANNERS, go, unsafe=True)


@router.get("/api/holdouts/{experiment_id}/report")
def report(experiment_id: str, request: Request) -> dict:
    def go(tx: Any, ctx: Any, svc: Any) -> dict:
        lift = Holdouts(tx, ctx.tenant_id, svc.clock).report(_id(experiment_id))
        return {"absolute": lift.absolute, "low": lift.low, "high": lift.high, "relative": lift.relative,
                "relative_low": lift.relative_low, "relative_high": lift.relative_high,
                "exposed_units": lift.exposed_units, "holdout_units": lift.holdout_units, "level": lift.level,
                "seed": lift.seed}
    return _run(request, PLAN_READERS, go, unsafe=False)


@router.get("/api/counterfactuals/{run_id}")
def view_counterfactual(run_id: str, request: Request) -> dict:
    return _run(request, PLAN_READERS, lambda tx, ctx, svc: Counterfactuals(tx, ctx.tenant_id, svc.clock).view(
        _id(run_id)), unsafe=False)


@router.post("/api/counterfactuals/{run_id}/links")
def issue_link(run_id: str, body: LinkBody, request: Request) -> dict:
    def go(tx: Any, ctx: Any, svc: Any) -> dict:
        extra = {} if body.ttl_hours is None else {"ttl_hours": body.ttl_hours}
        issued = Counterfactuals(tx, ctx.tenant_id, svc.clock).issue_link(
            _id(run_id), body.content_sha256, actor=ctx.human(), verifier=svc.verifier, **extra)
        return {"id": issued.link.id, "token": issued.token, "expires_at": issued.link.expires_at.isoformat()}
    return _run(request, REVIEWERS, go, unsafe=True)


@router.post("/api/counterfactuals/links/{link_id}/revoke")
def revoke_link(link_id: str, request: Request) -> dict:
    def go(tx: Any, ctx: Any, svc: Any) -> dict:
        link = Counterfactuals(tx, ctx.tenant_id, svc.clock).revoke_link(
            _id(link_id), actor=ctx.human(), verifier=svc.verifier)
        return {"id": link.id, "revoked_at": link.revoked_at.isoformat() if link.revoked_at else None}
    return _run(request, REVIEWERS, go, unsafe=True)


__all__ = ["router"]
