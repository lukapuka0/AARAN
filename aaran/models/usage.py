"""Session-only usage, estimated-cost, quota and sanitized error tracking."""

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass
class UsageRecord:
    timestamp: str
    provider_id: str
    model_id: str
    outcome: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost_usd: float | None = None
    error: str | None = None


class UsageTracker:
    def __init__(self):
        self.records = []

    def record(self, provider_id, model_id, outcome, usage=None, error=None):
        usage = usage or type("EmptyUsage", (), {})()
        safe_error = None if error is None else str(error)[:300]
        record = UsageRecord(
            timestamp=datetime.now(timezone.utc).isoformat(),
            provider_id=provider_id,
            model_id=model_id,
            outcome=outcome,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            estimated_cost_usd=getattr(usage, "estimated_cost_usd", None),
            error=safe_error,
        )
        self.records.append(record)
        return record

    def cost_total(self, provider_id=None):
        return sum(
            record.estimated_cost_usd or 0.0
            for record in self.records
            if record.outcome == "success" and (provider_id is None or record.provider_id == provider_id)
        )
