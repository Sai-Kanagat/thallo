# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Opt-in earned-reply recommendations. This package never sends replies."""

from thallo.engage.auto.recommend import (
    AutoReplyOptIn,
    Recommendation,
    ReplyKind,
    configure_opt_in,
    opt_in_for,
    recommend,
    recommend_in_tenant,
    task_type,
)

__all__ = ["AutoReplyOptIn", "Recommendation", "ReplyKind", "configure_opt_in", "opt_in_for", "recommend",
           "recommend_in_tenant", "task_type"]
