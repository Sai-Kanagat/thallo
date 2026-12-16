# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Manual image: a person uploads a photo or a finished graphic."""
from __future__ import annotations

from thallo.connections.manual_base import ManualProvider, Outcome, pending_media
from thallo.connections.registry import NoSettings, ProviderContext, ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode, MediaKind, MediaProvenance


class ManualImage(ManualProvider):
    capability = Capability.IMAGE

    def fulfil(self, request: c.Request) -> Outcome:
        assert isinstance(request, c.ImageRequest)
        prov = MediaProvenance.CLIENT_PHOTO if request.purpose == "upload" else MediaProvenance.CLIENT_GRAPHIC
        return Outcome(
            pending_media(request, MediaKind.IMAGE, "image/png", prov, request.width, request.height),
            title="Upload the image",
            steps=(f"Upload a {request.width}x{request.height} image.", "Say where it came from."),
            details={"purpose": request.purpose, "width": request.width, "height": request.height})


def create(ctx: ProviderContext) -> ManualImage:
    return ManualImage(ctx.clock)


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.IMAGE, "manual", ConnectionMode.MANUAL, create, settings_schema=NoSettings)
