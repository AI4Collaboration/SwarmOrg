"""Build additional CloudCast scenarios from the pinned, directed ADRS link profiles."""
import csv
from pathlib import Path
import random


_PROVIDERS = ("aws", "azure", "gcp")
# Reserve the original three development senders and the common test sender.
_RESERVED = {"aws:ap-northeast-1", "azure:australiaeast", "gcp:us-east1-b", "gcp:asia-southeast1-a"}
# Residual capacity of the measured links after unrelated traffic. The solver
# receives the resulting graph. Volumes, VM prices and provider caps stay fixed.
_FRACTIONS = {"dev": (0.02, 0.1, 1.0), "test": (0.02, 0.05, 0.1, 1.0)}


def extra_names(split: str) -> tuple[str, ...]:
    if split not in _FRACTIONS:
        raise ValueError("Expected dev or test split")
    return tuple(f"extra_{i:02d}.json" for i in range(len(_PROVIDERS) * len(_FRACTIONS[split])))


def extra_configs(profile_dir: Path, split: str, seed: int) -> dict[str, dict]:
    """Balance sender providers and available bandwidth with disjoint sender pools."""
    with (profile_dir / "cost.csv").open(newline="", encoding="utf-8") as f:
        links = {(r["src"], r["dest"]) for r in csv.DictReader(f)}
    with (profile_dir / "throughput.csv").open(newline="", encoding="utf-8") as f:
        rates = {(r["src_region"], r["dst_region"]) for r in csv.DictReader(f)
                 if float(r["throughput_sent"]) > 0}
    nodes = sorted({u for u, v in links} | {v for u, v in links})
    if not all((u, v) in links and (u, v) in rates for u in nodes for v in nodes if u != v):
        raise ValueError("CloudCast requires complete directed profiles")

    regions = {p: [u for u in nodes if u.startswith(p + ":")] for p in _PROVIDERS}
    if split == "test" and seed != 1:
        # Keep every sealed sender distinct from both calibration splits.
        # Reconstruct the public draws without reading private artifacts.
        used = set(_RESERVED)
        for label, fixed in (("dev", 0), ("test", 1)):
            used.update(c["source_node"] for c in _draw(regions, nodes, label, fixed).values())
        return _draw(regions, nodes, split, seed, exclude=used)
    return _draw(regions, nodes, split, seed)


def _draw(regions: dict[str, list[str]], nodes: list[str], split: str, seed: int,
          *, exclude: set[str] | None = None) -> dict[str, dict]:
    names = extra_names(split)
    rng = random.Random(f"cloudcast:{split}:{seed}")
    configs = {}
    for i, provider in enumerate(_PROVIDERS):
        if exclude is None:
            pool = [u for u in regions[provider] if u not in _RESERVED]
            pool = pool[int(split == "test")::2]  # disjoint calibration source pools
        else:
            pool = [u for u in regions[provider] if u not in exclude]
        sources = rng.sample(pool, len(_FRACTIONS[split]))
        for j, (src, fraction) in enumerate(zip(sources, _FRACTIONS[split])):
            # Every new fanout spans all three providers. Rotate the number of
            # destinations independently of the congestion level and source.
            count = 4 + (i + j) % 3
            dsts = [rng.choice([u for u in regions[p] if u != src]) for p in _PROVIDERS]
            dsts += rng.sample([u for u in nodes if u != src and u not in dsts], count - len(dsts))
            rng.shuffle(dsts)
            configs[names[len(configs)]] = {
                "source_node": src, "dest_nodes": dsts, "data_vol": 300,
                "num_partitions": (4, 8, 12)[(i - j) % 3], "throughput_fraction": fraction,
                "ingress_limit": {"aws": 10, "gcp": 16, "azure": 16},
                "egress_limit": {"aws": 5, "gcp": 7, "azure": 16},
            }
    return configs
