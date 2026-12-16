# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Known vendors for the openai_compatible provider, so a connection can name one instead of
typing a base_url.

A preset is only a constant URL. It grants nothing: the operator must still list the vendor's
origin in THALLO_OPENAI_COMPATIBLE_ORIGINS before any key or prompt goes there.
Addresses are from vendor documentation as remembered in Nov 2026; none has been called from here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

LimitField = Literal["max_tokens", "max_completion_tokens"]


@dataclass(frozen=True)
class Preset:
    base_url: str
    output_limit_field: LimitField = "max_tokens"


PRESETS: dict[str, Preset] = {
    "openai": Preset("https://api.openai.com/v1", "max_completion_tokens"),
    "mistral": Preset("https://api.mistral.ai/v1"),
    "deepseek": Preset("https://api.deepseek.com/v1"),
    "xai": Preset("https://api.x.ai/v1"),
    "groq": Preset("https://api.groq.com/openai/v1"),
    "together": Preset("https://api.together.xyz/v1"),
    "openrouter": Preset("https://openrouter.ai/api/v1"),
    "cohere": Preset("https://api.cohere.ai/compatibility/v1"),
    "qwen": Preset("https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
}
