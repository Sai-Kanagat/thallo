"""Vendor presets for openai_compatible: a name for a URL, never a permission."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from thallo.connections import ProviderUnavailable
from thallo.contracts import connection as c
from thallo.contracts.enums import Language, TextRole
from thallo.contracts.testing.samples import T
from thallo.providers.text import openai_compatible as oc
from thallo.providers.text.base import check_https, parse_origin
from thallo.providers.text.presets import PRESETS

from .conftest import FixtureTransport

PRICES = {"input_usd_per_mtok": "2", "output_usd_per_mtok": "10"}
# Frozen here too, so a changed address is a deliberate two-file edit: it decides where a key goes.
ORIGINS = {
    "openai": "https://api.openai.com", "mistral": "https://api.mistral.ai", "deepseek": "https://api.deepseek.com",
    "xai": "https://api.x.ai", "groq": "https://api.groq.com", "together": "https://api.together.xyz",
    "openrouter": "https://openrouter.ai", "cohere": "https://api.cohere.ai",
    "qwen": "https://dashscope-intl.aliyuncs.com",
}


def build(make_ctx, settings, origins, transport):
    ctx = make_ctx("openai_compatible", model="gpt-5-mini", settings={**PRICES, **settings})
    return oc.create(ctx, transport=transport, environ={oc.ORIGINS_ENV: origins})


def request() -> c.TextRequest:
    return c.TextRequest(tenant_id=T, role=TextRole.DRAFT, instructions="Write one line.", untrusted_data=("x",),
                         language=Language.EN, max_output_tokens=50)


def test_presets_are_canonical_https_and_frozen():
    assert {n: parse_origin(p.base_url) for n, p in PRESETS.items()} == {n: parse_origin(o) for n, o in ORIGINS.items()}
    assert all(check_https(p.base_url) == p.base_url for p in PRESETS.values())


@pytest.mark.parametrize("name", PRESETS)
def test_preset_calls_its_own_address_when_the_operator_allows_it(make_ctx, name):
    fx = FixtureTransport("openai_chat")
    build(make_ctx, {"preset": name}, ORIGINS[name], fx).run(request())
    assert [call.url for call in fx.calls] == [f"{PRESETS[name].base_url}/chat/completions"]
    assert fx.calls[0].body[PRESETS[name].output_limit_field] == 50


@pytest.mark.parametrize("name", PRESETS)
@pytest.mark.parametrize("origins", ["", "https://other.example"])
def test_a_preset_is_not_a_permission(make_ctx, name, origins):
    fx = FixtureTransport()
    prov = build(make_ctx, {"preset": name}, origins, fx)
    assert prov.health().connected is False
    with pytest.raises(ProviderUnavailable):
        prov.run(request())
    assert fx.calls == []


@pytest.mark.parametrize("bad", [{}, {"preset": "nope"}, {"preset": "https://evil.example"},
                                 {"preset": "openai", "base_url": "https://evil.example/v1"}])
def test_exactly_one_known_endpoint(bad):
    with pytest.raises(ValidationError):
        oc.OpenAICompatibleSettings.model_validate({**PRICES, **bad})


def test_the_connection_can_override_the_limit_field(make_ctx):
    fx = FixtureTransport("openai_chat")
    build(make_ctx, {"preset": "openai", "output_limit_field": "max_tokens"}, ORIGINS["openai"], fx).run(request())
    assert fx.calls[0].body["max_tokens"] == 50 and "max_completion_tokens" not in fx.calls[0].body
