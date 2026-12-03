from dataclasses import dataclass


@dataclass(frozen=True)
class DelayClassification:
    delay_seconds: int | None
    status: str


def calculate_delay(
    reported_delay_seconds: int | None,
    actual_timestamp: int | None = None,
    scheduled_timestamp: int | None = None,
) -> int | None:
    """Use explicit RT delay first; only compare times when both are known."""
    if reported_delay_seconds is not None:
        return int(reported_delay_seconds)
    if actual_timestamp is not None and scheduled_timestamp is not None:
        return int(actual_timestamp - scheduled_timestamp)
    return None


def classify_delay(
    delay_seconds: int | None, threshold_seconds: int | None = None
) -> DelayClassification:
    if threshold_seconds is None:
        from app.core.config import get_settings

        threshold_seconds = get_settings().delay_threshold_seconds
    if delay_seconds is None:
        return DelayClassification(None, "unknown")
    if delay_seconds < -threshold_seconds:
        return DelayClassification(delay_seconds, "early")
    if delay_seconds > threshold_seconds:
        return DelayClassification(delay_seconds, "delayed")
    return DelayClassification(delay_seconds, "on_time")
