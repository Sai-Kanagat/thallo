# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Any endpoint that speaks the OpenAI Chat Completions shape (OpenAI itself, Mistral, Groq,
OpenRouter, Together and similar), over plain HTTPS (no SDK is a dependency).

    POST {base_url}/chat/completions
    header: Authorization: Bearer <key>
    body:   model, messages=[{role: system, content}, {role: user, content}], max_tokens
    reply:  id, model, choices=[{message: {role, content}, finish_reason}],
            usage={prompt_tokens, completion_tokens}

A connection names a vendor from presets.py or gives a `base_url` (with the version path, e.g.
https://api.openai.com/v1; https only). Either is a tenant-writable setting, so it never decides on its own where
the key goes: the operator lists the origins the key may reach, in the environment,
    THALLO_OPENAI_COMPATIBLE_ORIGINS   comma-separated origins, e.g. https://api.openai.com
and the provider is unconfigured (no call, a pending task saying why) for a base_url whose
(scheme, host, port) is not exactly one of them, or when the list is unset.

Some endpoints want `max_completion_tokens` instead of `max_tokens`; `output_limit_field` says
which (a name the registry's secret-key filter accepts). Shape from the OpenAI API reference
as of Nov 2026; the test fixtures are written by hand from it, not captured, and compatible
vendors differ in small ways nobody here has checked.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping

from pydantic import field_validator, model_validator

from thallo.connections.registry import ProviderContext, ProviderRegistry
from thallo.connections.secret import Secret
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.providers.text.base import (
    Auth,
    HttpCall,
    HttpReply,
    HttpTextProvider,
    Origin,
    Parsed,
    PricedSettings,
    TextProviderError,
    Transport,
    check_https,
    need,
    parse_origin_list,
    system_text,
    tokens,
    user_text,
)
from thallo.providers.text.presets import PRESETS, LimitField

NAME = "openai_compatible"
ORIGINS_ENV = "THALLO_OPENAI_COMPATIBLE_ORIGINS"


class OpenAICompatibleSettings(PricedSettings):
    """Exactly one of `preset` (a vendor in presets.py) and `base_url`."""

    preset: str | None = None
    base_url: str | None = None
    output_limit_field: LimitField | None = None  # None: the preset's own, else max_tokens

    @field_validator("base_url")
    @classmethod
    def _https(cls, v: str | None) -> str | None:
        return None if v is None else check_https(v)

    @field_validator("preset")
    @classmethod
    def _known(cls, v: str | None) -> str | None:
        if v is not None and v not in PRESETS:
            raise ValueError("unknown preset")
        return v

    @model_validator(mode="after")
    def _one_endpoint(self) -> OpenAICompatibleSettings:
        if (self.preset is None) == (self.base_url is None):
            raise ValueError("set exactly one of preset and base_url")
        return self

    def endpoint(self) -> str:
        if self.preset is not None:
            return PRESETS[self.preset].base_url
        assert self.base_url is not None
        return self.base_url

    def limit_field(self) -> LimitField:
        if self.output_limit_field is not None:
            return self.output_limit_field
        return PRESETS[self.preset].output_limit_field if self.preset is not None else "max_tokens"


def chat_body(model: str | None, request: c.TextRequest, max_field: str) -> dict:
    return {"model": model,
            "messages": [{"role": "system", "content": system_text(request)},
                         {"role": "user", "content": user_text(request)}],
            max_field: request.max_output_tokens}


def parse_chat(reply: HttpReply, name: str) -> Parsed:
    b = reply.body
    need(isinstance(b, dict) and isinstance(b.get("choices"), list) and bool(b["choices"]), name, "choices")
    first = b["choices"][0]
    need(isinstance(first, dict), name, "choice")
    reason = first.get("finish_reason")
    if reason == "length":
        raise TextProviderError(f"{name} stopped at the token limit; the output is cut")
    if reason == "content_filter":
        raise TextProviderError(f"{name} filtered the output")
    message = first.get("message")
    need(isinstance(message, dict), name, "message")
    if message.get("refusal"):
        raise TextProviderError(f"{name} declined the request")
    content = message.get("content")
    need(isinstance(content, str), name, "content")
    tin, tout = chat_usage(reply) or (0, 0)
    return Parsed(content.strip(), tin, tout,
                  b.get("id") if isinstance(b.get("id"), str) else None,
                  b.get("model") if isinstance(b.get("model"), str) else None)


def chat_usage(reply: HttpReply) -> tuple[int, int] | None:
    usage = reply.body.get("usage") if isinstance(reply.body, dict) else None
    if not isinstance(usage, dict):
        return None
    return tokens(usage.get("prompt_tokens")), tokens(usage.get("completion_tokens"))


class OpenAICompatibleText(HttpTextProvider):
    name = NAME
    mode = ConnectionMode.HOSTED
    licence_note = "the endpoint vendor's terms; prompts and outputs leave this system"
    Settings = OpenAICompatibleSettings
    model_id = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")  # vendor/model ids; sent in the body only

    def __init__(self, ctx: ProviderContext, *, transport: Transport | None = None,
                 environ: Mapping[str, str] | None = None) -> None:
        super().__init__(ctx, transport=transport)
        self._origins_env = (os.environ if environ is None else environ).get(ORIGINS_ENV, "")

    def allowed_origins(self) -> frozenset[Origin]:
        return parse_origin_list(self._origins_env)

    def auth(self, secret: Secret) -> Auth:
        return Auth("authorization", secret, "Bearer ")

    def _base(self) -> str:
        assert isinstance(self.settings, OpenAICompatibleSettings)
        return self.settings.endpoint()

    def build_call(self, request: c.TextRequest, auth: Auth | None) -> HttpCall:
        assert isinstance(self.settings, OpenAICompatibleSettings)
        return HttpCall("POST", f"{self._base()}/chat/completions", {},
                        chat_body(self.model, request, self.settings.limit_field()), auth, self.settings.timeout_s)

    def parse(self, reply: HttpReply) -> Parsed:
        return parse_chat(reply, NAME)

    def usage(self, reply: HttpReply) -> tuple[int, int] | None:
        return chat_usage(reply)

    def health_call(self, auth: Auth | None) -> HttpCall:
        return HttpCall("GET", f"{self._base()}/models", {}, None, auth, 15.0)

    def health_ok(self, reply: HttpReply) -> bool:
        data = reply.body.get("data") if isinstance(reply.body, dict) else None
        return isinstance(data, list) and any(isinstance(m, dict) and m.get("id") == self.model for m in data)


def create(ctx: ProviderContext, transport: Transport | None = None,
           environ: Mapping[str, str] | None = None) -> OpenAICompatibleText:
    return OpenAICompatibleText(ctx, transport=transport, environ=environ)


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.TEXT, NAME, ConnectionMode.HOSTED, create, settings_schema=OpenAICompatibleSettings)
