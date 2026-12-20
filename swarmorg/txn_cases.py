"""Generate additional ADRS transaction batches at benchmark preparation time."""

import json
import random
from typing import NamedTuple


class _Profile(NamedTuple):
    transactions: int
    min_ops: int
    max_ops: int
    max_idle: int
    keys: int
    hot_keys: int
    hot_share: float
    write_share: float


# Vary batch size, transaction duration, locality and read/write contention.
# Asterisks are computation steps, so changing their positions changes lock timing.
_PROFILES = (
    _Profile(64, 4, 8, 2, 32, 0, 0, 0.55),      # Uniform access
    _Profile(96, 3, 7, 9, 80, 5, 0.65, 0.25),   # Read-heavy hot set
    _Profile(80, 6, 10, 4, 64, 9, 0.55, 0.85),  # Write-heavy hot set
    _Profile(72, 3, 14, 9, 56, 8, 0.45, 0.50),  # Mix short and long transactions
    _Profile(88, 4, 8, 12, 48, 3, 0.65, 0.65),  # Long computation between accesses
    _Profile(112, 5, 10, 5, 96, 20, 0.60, 0.45),  # Larger batch with more hot keys
)


def workload_names(split: str) -> tuple[str, ...]:
    """Extra names only. Sorting puts the original numbered workloads first."""
    if split not in ("dev", "test"):
        raise ValueError(f"Unknown workload split: {split}")
    size = len(_PROFILES) * (2 if split == "test" else 1)
    return tuple(f"WORKLOAD_{split.upper()}_{i:02d}" for i in range(1, size + 1))


def _transaction(profile: _Profile, rng: random.Random) -> str:
    n = rng.randint(profile.min_ops, profile.max_ops)
    hot = min(profile.hot_keys, sum(rng.random() < profile.hot_share for _ in range(n)))
    keys = rng.sample(range(1, profile.hot_keys + 1), hot)
    keys.extend(rng.sample(range(profile.hot_keys + 1, profile.keys + 1), n - hot))
    ops = [f"{'w' if rng.random() < profile.write_share else 'r'}-{key}" for key in keys]
    ops.extend(["*"] * rng.randint(0, profile.max_idle))
    rng.shuffle(ops)
    return " ".join(ops)


def extra_workloads(split: str, seed: int) -> dict[str, str]:
    """Return the JSON strings consumed by the upstream Workload constructor."""
    batches = {}
    for i, name in enumerate(workload_names(split)):
        profile = _PROFILES[i % len(_PROFILES)]
        # Each batch has its own stream, independent of generation order and split.
        rng = random.Random(f"txn-v2/{seed}/{name}")
        batch = {f"txn{j}": _transaction(profile, rng) for j in range(profile.transactions)}
        batches[name] = json.dumps(batch, separators=(",", ":"))
    return batches
