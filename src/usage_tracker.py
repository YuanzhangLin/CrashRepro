from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional


PRICE_USD_PER_M_TOKENS: Dict[str, Dict[str, float]] = {
    "deepseek-v4-flash": {"input": 0.14, "output": 0.28},
    "deepseek-chat": {"input": 0.14, "output": 0.28},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
    "qwen-max": {"input": 2.4 / 7.2, "output": 9.6 / 7.2},
    "qwen-vl-max": {"input": 1.6 / 7.2, "output": 4.0 / 7.2},
    "openai/gpt-5.5": {"input": 5.0, "output": 30.0},
    "gpt-5.5": {"input": 5.0, "output": 30.0},
    "openai/gpt-5.4-image-2": {"input": 8.0, "output": 15.0},
    "gpt-5.4-image-2": {"input": 8.0, "output": 15.0},
}


def _getattr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def extract_usage(response: Any) -> Dict[str, int]:
    usage = _getattr_or_key(response, "usage")
    prompt = _as_int(
        _getattr_or_key(usage, "prompt_tokens")
        or _getattr_or_key(usage, "input_tokens")
    )
    completion = _as_int(
        _getattr_or_key(usage, "completion_tokens")
        or _getattr_or_key(usage, "output_tokens")
    )
    total = _as_int(_getattr_or_key(usage, "total_tokens"))
    if total <= 0:
        total = prompt + completion
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


def price_for_model(model: str, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    if overrides:
        input_price = overrides.get("input_usd_per_m") or overrides.get("input")
        output_price = overrides.get("output_usd_per_m") or overrides.get("output")
        if input_price is not None or output_price is not None:
            return {"input": float(input_price or 0.0), "output": float(output_price or 0.0)}

    model_norm = (model or "").strip().lower()
    for key, price in PRICE_USD_PER_M_TOKENS.items():
        if key.lower() == model_norm or key.lower() in model_norm:
            return dict(price)
    return {"input": 0.0, "output": 0.0}


def estimate_cost_usd(usage: Dict[str, int], price: Dict[str, float]) -> float:
    return (
        usage.get("prompt_tokens", 0) * price.get("input", 0.0)
        + usage.get("completion_tokens", 0) * price.get("output", 0.0)
    ) / 1_000_000


@dataclass
class UsageTracker:
    label: str
    calls: list[Dict[str, Any]] = field(default_factory=list)

    def record(
        self,
        *,
        stage: str,
        model: str,
        response: Any = None,
        usage: Optional[Dict[str, int]] = None,
        price: Optional[Dict[str, float]] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        usage = usage or extract_usage(response)
        price = price or price_for_model(model)
        cost = estimate_cost_usd(usage, price)
        item = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            "model": model,
            "usage": usage,
            "price_usd_per_m_tokens": price,
            "cost_usd": round(cost, 8),
            "usage_available": bool(usage.get("total_tokens")),
        }
        if meta:
            item["meta"] = meta
        self.calls.append(item)
        return item

    def extend(self, records: Iterable[Dict[str, Any]]) -> None:
        self.calls.extend(dict(r) for r in records)

    def summary(self) -> Dict[str, Any]:
        totals = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
            "calls": len(self.calls),
            "calls_with_usage": 0,
        }
        by_stage: Dict[str, Dict[str, Any]] = {}
        by_model: Dict[str, Dict[str, Any]] = {}
        for item in self.calls:
            usage = item.get("usage") or {}
            totals["prompt_tokens"] += _as_int(usage.get("prompt_tokens"))
            totals["completion_tokens"] += _as_int(usage.get("completion_tokens"))
            totals["total_tokens"] += _as_int(usage.get("total_tokens"))
            totals["cost_usd"] += float(item.get("cost_usd") or 0.0)
            if item.get("usage_available"):
                totals["calls_with_usage"] += 1

            for bucket, key in ((by_stage, item.get("stage") or "unknown"), (by_model, item.get("model") or "unknown")):
                cur = bucket.setdefault(
                    key,
                    {
                        "calls": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "cost_usd": 0.0,
                    },
                )
                cur["calls"] += 1
                cur["prompt_tokens"] += _as_int(usage.get("prompt_tokens"))
                cur["completion_tokens"] += _as_int(usage.get("completion_tokens"))
                cur["total_tokens"] += _as_int(usage.get("total_tokens"))
                cur["cost_usd"] += float(item.get("cost_usd") or 0.0)

        totals["cost_usd"] = round(totals["cost_usd"], 8)
        for bucket in (by_stage, by_model):
            for cur in bucket.values():
                cur["cost_usd"] = round(cur["cost_usd"], 8)
        return {
            "label": self.label,
            "totals": totals,
            "by_stage": by_stage,
            "by_model": by_model,
            "calls": self.calls,
        }
