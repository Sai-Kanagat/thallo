# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The signed-in tenant's previous-day morning page (WP-47).

  GET /api/morning  previous local day, 30-day channel cost and leak summary, owner queue

The route is intentionally a standalone router. The app's shared router list is owned elsewhere;
the required mount is reported with the implementation.
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from api.context import PLAN_READERS, member, services
from thallo.reports import morning as report

router = APIRouter(prefix="/api/morning")


@router.get("")
def get_morning(request: Request) -> dict:
    ctx = member(request, PLAN_READERS)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        return report.build(tx, svc.clock.now(), ctx.tenant_id)


__all__ = ["get_morning", "router"]
