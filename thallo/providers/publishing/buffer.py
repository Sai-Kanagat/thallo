# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Buffer GraphQL text scheduling through an injected fixture transport."""
from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, ValidationError

from thallo.connections.errors import InvalidConnection, ProviderUnavailable
from thallo.connections.registry import ProviderContext, ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, Channel, ConnectionMode
from thallo.contracts.testing.mocks import MockProvider
from thallo.providers.publishing.postiz_base import RawCall, RawReply, TransportError
from thallo.publish.context import current
from thallo.publish.errors import NotSent, OutcomeUnknown

ENDPOINT = "https://api.buffer.com"
CREATE = """mutation Schedule($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id } }
  }
}"""


class BufferSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channels: dict[Channel, str]


class Buffer:
    capability = Capability.PUBLISHING
    name = "buffer"
    mode = ConnectionMode.HOSTED

    def __init__(self, ctx: ProviderContext, *, transport: Callable[[RawCall], RawReply] | None = None):
        self.ctx = ctx
        self.transport = transport
        try:
            self.settings = BufferSettings.model_validate(ctx.connection.settings)
        except ValidationError:
            self.settings = None

    def describe(self) -> c.ProviderInfo:
        return c.ProviderInfo(capability=self.capability, name=self.name, mode=self.mode,
                              limits={"fixture_only": True, "text_only": True, "idempotency_key": False},
                              sends_externally=True, licence_note="Buffer terms apply to a live integration")

    def health(self) -> c.Health:
        connected = bool(self.transport and self.settings and self.settings.channels)
        return c.Health(connected=connected, checked_at=self.ctx.clock.now(),
                        detail=None if connected else "Buffer fixture transport or channel settings unavailable")

    def estimate(self, request: c.Request) -> c.Estimate:
        c.check_request(self, request)
        if request.tenant_id != self.ctx.tenant_id:
            raise InvalidConnection("this connection belongs to another tenant")
        if self.transport is None or self.settings is None:
            raise ProviderUnavailable("Buffer fixture transport or channel settings unavailable")
        if isinstance(request, c.ReadbackRequest):
            raise ProviderUnavailable("Buffer readback requires manual confirmation")
        assert isinstance(request, c.PublishRequest)
        if request.media_sha256 or not self.settings.channels.get(request.channel):
            raise ProviderUnavailable("Buffer requires a mapped channel and text-only content")
        if request.scheduled_for is None or request.scheduled_for <= self.ctx.clock.now():
            raise ProviderUnavailable("Buffer requires an explicit future schedule")
        return c.Estimate(cost_eur=Decimal(0), seconds=1)

    def run(self, request: c.Request) -> c.RunResult:
        estimate = self.estimate(request)
        c.check_cap(estimate, request)
        assert isinstance(request, c.PublishRequest) and request.scheduled_for is not None
        assert self.settings is not None and self.transport is not None
        ctx = current()
        if ctx is None:
            raise NotSent("only the publisher may stage a Buffer send", retryable=False)
        ctx.verify(request)
        if request.scheduled_for != ctx.requested_at:
            raise NotSent("Buffer schedule differs from the staged time", retryable=False)
        payload = {"query": CREATE, "variables": {"input": {
            "text": request.text, "channelId": self.settings.channels[request.channel],
            "schedulingType": "automatic", "mode": "customScheduled",
            "dueAt": request.scheduled_for.astimezone(UTC).isoformat(),
        }}}
        try:
            reply = self.transport(RawCall("POST", ENDPOINT, json.dumps(payload).encode(), "application/json"))
        except TransportError as exc:
            if exc.reached:
                raise OutcomeUnknown("Buffer may have received the schedule") from None
            raise NotSent("Buffer could not be reached", retryable=True) from None
        data = reply.body.get("data") if isinstance(reply.body, dict) else None
        result = data.get("createPost") if isinstance(data, dict) else None
        accepted = isinstance(result, dict) and result.get("__typename") == "PostActionSuccess"
        post = result.get("post") if accepted else None
        post_id = post.get("id") if isinstance(post, dict) else None
        if not 200 <= reply.status < 300 or not isinstance(post_id, str) or not post_id:
            raise OutcomeUnknown("Buffer did not confirm the schedule; check before retrying")
        return c.RunResult(output=c.PublishResult(status="scheduled", external_id=post_id),
                           external_ids={"post_id": post_id}, cost_eur=estimate.cost_eur,
                           provenance=c.Provenance(made_by="provider", provider=self.name, mode=self.mode,
                                                   made_at=self.ctx.clock.now()))

    def mock(self) -> MockProvider:
        return MockProvider(self.capability, self.ctx.clock, name="mock-buffer")


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.PUBLISHING, Buffer.name, Buffer.mode, Buffer, settings_schema=BufferSettings)
