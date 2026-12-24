"""Billing observations only. No decisions or provider calls depend on these values."""

from decimal import Decimal

from pydantic import Field

from turul.config import Strict


class Rates(Strict):
    input_tokens: float = Field(ge=0, allow_inf_nan=False)
    output_tokens: float = Field(ge=0, allow_inf_nan=False)
    cache_read: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cache_write: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    def estimate(self, event):
        total = Decimal(0)
        for field, rate in self.model_dump().items():
            count = event.get(field)
            if count is None or (count and rate is None):
                return None
            total += Decimal(count) * Decimal(str(rate or 0))
        return float(total / 1_000_000)


def summarize(rows):
    groups = {}
    for row in rows:
        event = row["data"]
        key = (event["provider"], event["model"], row["phase"])
        group = groups.setdefault(
            key, {"provider": key[0], "model": key[1], "phase": key[2], "calls": 0}
        )
        group["calls"] += 1
        for unit in (
            "input_tokens",
            "output_tokens",
            "cache_read",
            "cache_write",
            "reasoning_tokens",
            "nano_aiu",
            "estimated_usd",
            "actual_usd",
        ):
            prior, value = group.get(unit, 0), event.get(unit)
            group[unit] = prior + value if prior is not None and value is not None else None
    return list(groups.values())
