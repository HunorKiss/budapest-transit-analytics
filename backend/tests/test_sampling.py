from datetime import date

import pytest

from app.core.config import Settings
from app.services.sampling import QuotaTracker, SamplingPolicy, trip_fraction


def test_trip_fraction_is_deterministic_and_process_independent():
    assert trip_fraction("trip-1") == trip_fraction("trip-1")
    assert 0.0 <= trip_fraction("trip-1") < 1.0
    # Literal value: fails if the hash function or digest size changes.
    assert trip_fraction("trip-1") == pytest.approx(0.1600670141, abs=1e-9)


def test_keep_rate_matches_configured_rate():
    policy = SamplingPolicy({3: 0.15}, 0.1)
    kept = sum(policy.keeps(f"trip-{i}", 3) for i in range(20_000))
    assert 0.13 * 20_000 <= kept <= 0.17 * 20_000


def test_rate_one_keeps_all_and_zero_keeps_none():
    policy = SamplingPolicy({1: 1.0, 3: 0.0}, 0.1)
    assert all(policy.keeps(f"t{i}", 1) for i in range(500))
    assert not any(policy.keeps(f"t{i}", 3) for i in range(500))


def test_unknown_or_missing_type_uses_default_rate():
    policy = SamplingPolicy({1: 1.0}, 0.0)
    assert policy.rate(77) == 0.0
    assert policy.rate(None) == 0.0
    assert not policy.keeps("t1", None)


def test_decision_is_the_same_across_snapshots():
    policy = SamplingPolicy({3: 0.15}, 0.1)
    first = [policy.keeps(f"t{i}", 3) for i in range(300)]
    assert first == [policy.keeps(f"t{i}", 3) for i in range(300)]


def test_quota_counts_events_and_admits_stored_events():
    day = date(2026, 1, 5)
    cell = (day, 3, 8)
    quota = QuotaTracker.build({cell: 1}, {(day, "known", 1)}, cap=3)
    assert quota.admit(day, "new-1", 1, cell) is True
    assert quota.admit(day, "new-1", 2, cell) is True  # a second stop is a second event
    assert quota.admit(day, "new-1", 3, cell) is False
    assert quota.admit(day, "known", 1, cell) is True
    assert quota.admit(day, "new-1", 1, cell) is True  # admitted earlier, keeps updating
    assert quota.cell_counts[cell] == 3
    assert quota.admit(day, "other-cell", 1, (day, 3, 9)) is True


def test_sampling_rates_setting_is_parsed():
    settings = Settings(sampling_rates="3:0.25, 1:1")
    assert settings.sampling_rate_map == {3: 0.25, 1: 1.0}
    assert SamplingPolicy.from_settings(settings).rate(3) == 0.25


@pytest.mark.parametrize("raw", ["3", "x:0.5", "3:abc", "3:1.5", "3:-0.1"])
def test_sampling_rates_parsing_errors(raw):
    with pytest.raises(ValueError):
        Settings(sampling_rates=raw).sampling_rate_map
