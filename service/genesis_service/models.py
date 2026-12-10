"""Allowed AI models, per-model request policy and the price table (no I/O).

Only these three ids are accepted anywhere (CLI, API, settings.json). Request
policy for every model (enforced in providers/anthropic_provider.py and tested in
tests/unit/test_models_metrics.py): no ``thinking`` parameter, no
``budget_tokens``, no sampling parameters (temperature/top_p/top_k), no forced
``tool_choice`` - structured outputs (``output_config.format``) with an explicit
``output_config.effort``. Server-side refusal fallback (``fallbacks="default"``
with beta ``server-side-fallback-2026-07-01``) only where the model supports it;
Haiku 5.5 has none, so a refusal there is a failed job.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

DEFAULT_MODEL = "claude-opus-5-5"


@dataclass(frozen=True)
class ModelProfile:
    model_id: str
    label: str
    server_fallback: bool
    # USD per 1M tokens. LIST PRICES 2026-11, VERIFY before relying on cost figures.
    input_per_m: float
    output_per_m: float
    cache_read_per_m: Optional[float]
    long_prompt_threshold: Optional[int] = None      # tokens; above it the long-prompt prices apply
    long_input_per_m: Optional[float] = None
    long_output_per_m: Optional[float] = None


# TODO(verify): Haiku 5.5 cache-read price unknown at the time of writing; cache reads are
# then billed at the input price in our estimate (upper bound) and flagged in the row.
HAIKU_CACHE_READ_PER_M: Optional[float] = None

MODELS: Dict[str, ModelProfile] = {
    "claude-opus-5-5": ModelProfile("claude-opus-5-5", "Opus 5.5", True, 4.00, 20.00, 0.20),
    "claude-sonnet-5-5": ModelProfile("claude-sonnet-5-5", "Sonnet 5.5", True, 2.00, 10.00, 0.10),
    "claude-haiku-5-5": ModelProfile("claude-haiku-5-5", "Haiku 5.5", False, 0.10, 0.50, HAIKU_CACHE_READ_PER_M,
                                     long_prompt_threshold=100_000, long_input_per_m=0.50,
                                     long_output_per_m=2.50),
}
ALLOWED_MODELS = tuple(MODELS)


class UnknownModel(ValueError):
    pass


def check_model(model_id: str) -> str:
    if not isinstance(model_id, str) or model_id not in MODELS:
        raise UnknownModel(f"model must be one of {list(ALLOWED_MODELS)}")
    return model_id


def cost_usd(model_id: str, input_tokens: int = 0, output_tokens: int = 0, cache_read: int = 0,
             cache_creation: int = 0) -> Dict[str, object]:
    """Estimated cost of one call. Cache-creation tokens are billed at the input price
    (estimate). Returns {"usd": float, "estimated": [notes]}."""
    p = MODELS[check_model(model_id)]
    notes = []
    prompt = int(input_tokens) + int(cache_read) + int(cache_creation)
    inp, out = p.input_per_m, p.output_per_m
    if p.long_prompt_threshold is not None and prompt > p.long_prompt_threshold:
        inp, out = p.long_input_per_m or inp, p.long_output_per_m or out
        notes.append("long_prompt_price")
    cr = p.cache_read_per_m
    if cr is None:
        cr = inp
        if cache_read:
            notes.append("cache_read_price_unknown")
    usd = (int(input_tokens) * inp + int(cache_creation) * inp + int(cache_read) * cr
           + int(output_tokens) * out) / 1_000_000
    return {"usd": round(usd, 8), "estimated": notes}
