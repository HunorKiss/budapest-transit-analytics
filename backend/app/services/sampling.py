"""Deterministic per-trip sampling and per-cell daily quotas for delay events."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from hashlib import blake2b

from app.core.config import Settings

Cell = tuple  # (local_date, vehicle_type, local_hour)


def trip_fraction(trip_id: str) -> float:
    """Stable value in [0, 1) for a trip id. Not Python hash(): that is salted per process."""
    digest = blake2b(trip_id.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2**64


@dataclass(frozen=True)
class SamplingPolicy:
    rates: Mapping[int, float]
    default_rate: float = 0.1

    @classmethod
    def from_settings(cls, settings: Settings) -> "SamplingPolicy":
        return cls(settings.sampling_rate_map, settings.sampling_default_rate)

    def rate(self, vehicle_type: int | None) -> float:
        if vehicle_type is None:
            return self.default_rate
        return self.rates.get(vehicle_type, self.default_rate)

    def keeps(self, trip_id: str, vehicle_type: int | None) -> bool:
        """Depends only on trip id and vehicle type, so a kept trip is kept in every snapshot."""
        return trip_fraction(trip_id) < self.rate(vehicle_type)


@dataclass
class QuotaTracker:
    """Caps new events per (local_date, vehicle_type, local_hour) cell.

    Every event that is not stored yet counts against its cell. Events that are
    already stored are always admitted so they keep updating.
    """

    cell_counts: dict[Cell, int]
    known_events: set[tuple]
    cap: int
    _admitted: set[tuple] = field(default_factory=set)

    @classmethod
    def build(
        cls, cell_counts: Mapping[Cell, int], known_events: Iterable[tuple], cap: int
    ) -> "QuotaTracker":
        return cls(dict(cell_counts), set(known_events), cap)

    def admit(self, service_date, trip_id: str, stop_sequence: int, cell: Cell) -> bool:
        key = (service_date, trip_id, stop_sequence)
        if key in self.known_events or key in self._admitted:
            return True
        if self.cell_counts.get(cell, 0) >= self.cap:
            return False
        self.cell_counts[cell] = self.cell_counts.get(cell, 0) + 1
        self._admitted.add(key)
        return True
