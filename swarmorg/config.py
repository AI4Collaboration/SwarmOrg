"""Declarative JSON environment/profile loader supporting any OpenAI-compatible API, arbitrary models, model maps, and OSS guards."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[1]
CONFIGS_DIR = REPO / "configs"
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_SAFE_ALIAS_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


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


def _make_alias(model_id: str) -> str:
    tail = model_id.rsplit("/", 1)[-1]
    alias = _SAFE_ALIAS_RE.sub("-", tail).strip("-._").lower()
    return alias or "custom-model"


def load_env(profile_or_path: str | Path | None = None) -> dict[str, Any]:
    """Load a declarative SwarmOrg environment JSON (supports `extends` inheritance + OpenAI-compatible env overrides)."""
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

    # Standard OpenAI-compatible & SwarmOrg environment overrides (priority: OPENAI_BASE_URL > SWARMORG_API_BASE > config)
    if os.environ.get("OPENAI_BASE_URL"):
        data["api_base"] = os.environ["OPENAI_BASE_URL"].strip()
    elif os.environ.get("SWARMORG_API_BASE"):
        data["api_base"] = os.environ["SWARMORG_API_BASE"].strip()
    if os.environ.get("SWARMORG_DOCKER_IMAGE"):
        data["sandbox"]["image"] = os.environ["SWARMORG_DOCKER_IMAGE"]
    if os.environ.get("SWARMORG_COHORT_SECONDS"):
        data["cohort_seconds"] = int(os.environ["SWARMORG_COHORT_SECONDS"])
    if os.environ.get("SWARMORG_HARNESS"):
        data["harness"] = os.environ["SWARMORG_HARNESS"]
    return data


def _is_local_base_url(api_base: str) -> bool:
    try:
        host = (urlparse(api_base).hostname or "").lower()
        return host in _LOCAL_HOSTS
    except Exception:
        return False


def resolve_api_key(key_file: str | Path | None = None, *, api_base: str = "") -> str:
    """Resolve API key from --key-file, env files, or OPENAI_API_KEY / OPENROUTER_API_KEY (optional for local servers)."""
    for path_candidate in (
        key_file,
        os.environ.get("OPENAI_API_KEY_FILE"),
        os.environ.get("OPENROUTER_API_KEY_FILE"),
    ):
        if path_candidate:
            p = Path(path_candidate).expanduser()
            if p.is_file():
                val = p.read_text().strip()
                if val:
                    return val
    for env_name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    if api_base and _is_local_base_url(api_base):
        return "not-required"
    raise RuntimeError(
        "Missing API key. Set OPENAI_API_KEY (or OPENROUTER_API_KEY), OPENAI_API_KEY_FILE, or --key-file "
        "(local http://localhost / http://127.0.0.1 endpoints require no key)."
    )


def select_models(
    env_cfg: dict[str, Any],
    names: list[str] | None = None,
    *,
    oss_only: bool | None = None,
    custom_models: list[str] | None = None,
    model_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Select either registered catalog aliases (with optional --model-map) or arbitrary OpenAI-compatible served model IDs."""
    # Explicit custom served model ID(s) (via --model or OPENAI_MODEL) bypass catalog alias lookup cleanly
    if custom_models:
        seen_aliases: set[str] = set()
        selected: list[dict[str, Any]] = []
        for raw_id in custom_models:
            mid = raw_id.strip()
            if not mid:
                continue
            # If the user passed a known catalog alias, inherit its tuned TPM/inflight settings
            if mid in env_cfg["models"]:
                entry = {"alias": mid, **env_cfg["models"][mid]}
                if model_map and mid in model_map:
                    entry["model_id"] = model_map[mid]
                selected.append(entry)
                seen_aliases.add(mid)
                continue
            alias = _make_alias(mid)
            base_alias, idx = alias, 2
            while alias in seen_aliases:
                alias = f"{base_alias}-{idx}"
                idx += 1
            seen_aliases.add(alias)
            selected.append({
                "alias": alias,
                "model_id": mid,
                "free_oss": True,
                "tpm_limit": 0,
                "max_inflight": 128,
            })
        if not selected:
            raise ValueError("No valid model IDs provided")
        return selected

    enforce_oss = env_cfg.get("oss_only", True) if oss_only is None else oss_only
    catalog = env_cfg["models"]
    chosen = list(names) if names else list(env_cfg["default_models"])
    unknown = [n for n in chosen if n not in catalog]
    if unknown:
        raise ValueError(
            f"Unknown model alias(es): {unknown}. Available catalog aliases: {sorted(catalog)}. "
            f"To run any arbitrary OpenAI-compatible model ID, pass --model <served-model-id> (or set OPENAI_MODEL)."
        )
    if enforce_oss:
        blocked = [n for n in chosen if not catalog[n].get("free_oss", False)]
        if blocked:
            raise ValueError(
                f"Paid/closed models blocked under oss_only: {blocked}. "
                f"Allowed free OSS models: {sorted(k for k, v in catalog.items() if v.get('free_oss'))}"
            )
    result = []
    for n in chosen:
        entry = {"alias": n, **catalog[n]}
        if model_map and n in model_map:
            entry["model_id"] = model_map[n]
        result.append(entry)
    return result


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
