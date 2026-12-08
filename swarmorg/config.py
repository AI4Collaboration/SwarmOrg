"""Declarative JSON environment/profile loader with env-var expansion and --oss-only enforcement."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
from typing import Any

REPO = Path(__file__).resolve().parents[1]
CONFIGS_DIR = REPO / "configs"
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def _expand_vars(obj: Any) -> Any:
    if isinstance(obj, str):
        def _sub(m: re.Match[str]) -> str:
            val = os.environ.get(m.group(1))
            if val is not None and val != "":
                return val
            return m.group(2) if m.group(2) is not None else ""
        return _ENV_VAR_RE.sub(_sub, obj)
    if isinstance(obj, list):
        return [_expand_vars(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _expand_vars(v) for k, v in obj.items()}
    return obj


def load_env(profile_or_path: str | Path | None = None) -> dict[str, Any]:
    """Load a declarative SwarmOrg environment JSON (supports `extends` inheritance + env overrides)."""
    raw_ref = profile_or_path or os.environ.get("SWARMORG_ENV") or "default"
    ref_str = str(raw_ref)
    candidate = Path(ref_str)
    if not candidate.is_file():
        named = CONFIGS_DIR / (ref_str if ref_str.endswith(".json") else f"env.{ref_str}.json")
        if named.is_file():
            candidate = named
        else:
            raise FileNotFoundError(f"SwarmOrg environment config not found: {raw_ref}")
    data = json.loads(candidate.read_text())
    parent_ref = data.pop("extends", None)
    if parent_ref:
        parent_path = (candidate.parent / parent_ref).resolve()
        data = _deep_merge(load_env(parent_path), data)
    data = _expand_vars(data)

    # Allow clean environment variable overrides without editing files
    if os.environ.get("SWARMORG_DOCKER_IMAGE"):
        data["sandbox"]["image"] = os.environ["SWARMORG_DOCKER_IMAGE"]
    if os.environ.get("SWARMORG_API_BASE"):
        data["api_base"] = os.environ["SWARMORG_API_BASE"]
    if os.environ.get("SWARMORG_COHORT_SECONDS"):
        data["cohort_seconds"] = int(os.environ["SWARMORG_COHORT_SECONDS"])
    if os.environ.get("SWARMORG_HARNESS"):
        data["harness"] = os.environ["SWARMORG_HARNESS"]
    return data


def resolve_api_key(key_file: str | Path | None = None) -> str:
    """Resolve OpenRouter / OpenAI-compatible API key from flag, env file, or env var."""
    for path_candidate in (
        key_file,
        os.environ.get("OPENROUTER_API_KEY_FILE"),
        os.environ.get("OPENAI_API_KEY_FILE"),
    ):
        if path_candidate:
            p = Path(path_candidate).expanduser()
            if p.is_file():
                val = p.read_text().strip()
                if val:
                    return val
    for env_name in ("OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    raise RuntimeError(
        "Missing API key. Set OPENROUTER_API_KEY, OPENROUTER_API_KEY_FILE, OPENAI_API_KEY, or --key-file."
    )


def select_models(env_cfg: dict[str, Any], names: list[str] | None = None, *, oss_only: bool | None = None) -> list[dict[str, Any]]:
    enforce_oss = env_cfg.get("oss_only", True) if oss_only is None else oss_only
    catalog = env_cfg["models"]
    chosen = list(names) if names else list(env_cfg["default_models"])
    unknown = [n for n in chosen if n not in catalog]
    if unknown:
        raise ValueError(f"Unknown model alias(es): {unknown}. Available: {sorted(catalog)}")
    if enforce_oss:
        blocked = [n for n in chosen if not catalog[n].get("free_oss", False)]
        if blocked:
            raise ValueError(
                f"Paid/closed models blocked under oss_only: {blocked}. "
                f"Allowed free OSS models: {sorted(k for k, v in catalog.items() if v.get('free_oss'))}"
            )
    return [{"alias": n, **catalog[n]} for n in chosen]


def compute_account_memory_mb(env_cfg: dict[str, Any], population: int) -> int:
    override = os.environ.get("SWARMORG_ACCOUNT_MEMORY_MB")
    if override is not None:
        return max(32, int(override))
    sb = env_cfg["sandbox"]
    default_mb = int(sb.get("account_memory_default_mb", 512))
    min_mb = int(sb.get("account_memory_min_mb", 64))
    scale_above = int(sb.get("scale_memory_above_population", 32))
    fraction = float(sb.get("host_memory_fraction", 0.75))
    if population > scale_above:
        try:
            host_mb = (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) // (1024 * 1024)
            return max(min_mb, min(default_mb, int(host_mb * fraction) // population))
        except (OSError, ValueError, AttributeError):
            pass
    return default_mb
