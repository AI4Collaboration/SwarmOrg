"""Load the study catalog and resolve transport settings without submitting requests."""
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from swarmorg import prompt_cache
from swarmorg.identity import validate_deployments
from swarmorg.scoring import unique_fields


_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def _expand(obj: Any) -> Any:
    if isinstance(obj, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), obj) if "${" in obj else obj
    if isinstance(obj, list):
        return [_expand(x) for x in obj]
    return {k: _expand(v) for k, v in obj.items()} if isinstance(obj, dict) else obj


def _runner_config(study):
    """Keep earlier schedules reproducible without duplicating deployment IDs."""
    path = Path(__file__).with_name("inputs") / "runner-defaults.json"
    cfg = json.loads(path.read_bytes(), object_pairs_hook=unique_fields) | study
    cfg["research"] = study["research"] | cfg.pop("archived_pilots")
    # A separate assignment reuses the formal tasks, sizes and budgets. Keep the
    # formal catalog and the two owners' schedules intact, including on resume.
    cfg["research"]["owners"] = study["research"]["owners"] | {
        name: [job["alias"]] for name, job in study.get("supplements", {}).items()
    }
    # The generic runner uses a smaller catalog and opts into extra models by design.
    models = study["models"].copy()
    cfg["portfolio_extra_models"] = {a: models.pop(a) for a in cfg["portfolio_extra_models"]}
    ablation = cfg["turn_ablation"]
    ablation["extra_models"] = {a: models.pop(a) for a in ablation["extra_models"]}
    cfg["models"] = models
    return cfg


def research_assignments():
    return tuple(load_config()["research"]["owners"])


def load_config(path: str | Path | None = None, *, for_portfolio: bool = False) -> dict[str, Any]:
    study = json.loads(Path(__file__).with_name("config.json").read_bytes(), object_pairs_hook=unique_fields)
    cfg = _runner_config(study)
    if for_portfolio:
        # A partial overrides file must not silently enable topic tools.
        # Explicit legacy comparisons can still set comms.minimal to false.
        cfg["comms"]["minimal"] = True
    if path is not None:
        overrides = json.loads(Path(path).expanduser().read_bytes(), object_pairs_hook=unique_fields)
        if overrides == study:
            overrides = {}
        if not isinstance(overrides, dict) or overrides.keys() - cfg.keys() - {"response_bash_seconds"}:
            raise ValueError("Expected a JSON object with settings from config.json")
        for key, value in overrides.items():
            if key == "models":
                if not isinstance(value, dict) or value.keys() - cfg["models"].keys():
                    raise ValueError("Per-model settings must use catalog aliases")
                for alias, settings in value.items():
                    entry = cfg["models"][alias]
                    if (not isinstance(settings, dict) or settings.keys() - {"model_id", "tpm_limit", "rpm_limit", "max_inflight"}
                            or settings.get("model_id", entry["model_id"]) != entry["model_id"]):
                        raise ValueError("Only pacing can be overridden per model; use --model-map for deployment IDs")
                    entry.update(settings)
            elif key == "comms":
                if not isinstance(value, dict) or value.keys() - cfg[key].keys():
                    raise ValueError("Only comms.minimal can be overridden")
                for k in value.keys() - {"minimal"}:
                    if type(value[k]) is not type(cfg[key][k]) or value[k] != cfg[key][k]:
                        raise ValueError("Only comms.minimal can be overridden")
                cfg[key].update(value)
                minimal_comms(cfg)
            elif key in ("default_suite", "turn_ablation", "portfolio_main", "research", "supplements",
                         "portfolio_extra_models", "focused", "repeats", "oss_only"):
                if value != cfg[key]:
                    raise ValueError(f"Cannot override {key} in the focused matrix")
            elif isinstance(cfg.get(key), dict):
                optional = ({"history_event", "history_trigger", "separate_local_checks", "dev_case_workers",
                             "async_shell", "stagger_seconds"} if key == "portfolio" else set())
                if not isinstance(value, dict) or value.keys() - cfg[key].keys() - optional:
                    raise ValueError(f"Invalid {key} settings")
                cfg[key].update(value)
            else:
                cfg[key] = value
    cfg = _expand(cfg)
    if os.environ.get("OPENAI_BASE_URL"):
        cfg["api_base"] = os.environ["OPENAI_BASE_URL"].strip()
    if os.environ.get("SWARMORG_DOCKER_IMAGE"):
        cfg["sandbox"]["image"] = os.environ["SWARMORG_DOCKER_IMAGE"]
    return cfg


def resolve_api_key(key_file: Path | None = None, *, api_base: str = "") -> str:
    """Use one credential for the supplied gateway, regardless of model family."""
    if key_file is None and prompt_cache.is_openrouter(api_base):
        for name in ("OPENROUTER_API_KEY", "OPENROUTER"):
            if key := os.getenv(name, "").strip():
                return key
    if key_file is None and (filename := os.getenv("OPENAI_API_KEY_FILE")):
        key_file = Path(filename)
    if key_file:
        key = key_file.expanduser().read_text().strip()
        if not key:
            raise ValueError("Empty gateway key file")
        return key
    if key := os.getenv("OPENAI_API_KEY", "").strip():
        return key
    if urlparse(api_base).hostname in _LOCAL_HOSTS:
        return "not-required"
    if prompt_cache.is_openrouter(api_base):
        raise RuntimeError("Set OPENROUTER_API_KEY or OPENROUTER for OpenRouter or pass --key-file.")
    raise RuntimeError("Set OPENAI_API_KEY, OPENAI_API_KEY_FILE or --key-file for the gateway.")


def select_models(cfg: dict, aliases: list[str] | None = None) -> list[dict]:
    """The catalog is the roster. CLI filters cannot add or silently substitute models."""
    catalog = cfg["models"]
    if not isinstance(catalog, dict) or not catalog:
        raise ValueError("Expected a nonempty model catalog")
    by_id = {entry["model_id"]: name for name, entry in catalog.items()}
    if len(by_id) != len(catalog):
        raise ValueError("Duplicate model IDs in config.json")
    model_map = cfg.get("model_map", {})
    if not isinstance(model_map, dict) or model_map.keys() - catalog.keys():
        raise ValueError("--model-map must map known catalog aliases to gateway IDs")
    deployments = {name: model_map.get(name, m["model_id"]) for name, m in catalog.items()}
    validate_deployments(catalog, deployments)
    chosen = dict.fromkeys(by_id.get(name, name) for name in (catalog if aliases is None else aliases))
    if not chosen or chosen.keys() - catalog.keys():
        raise ValueError("Select aliases or model IDs from config.json")
    return [
        {**catalog[name], "alias": name, "catalog_id": catalog[name]["model_id"], "model_id": deployments[name]}
        for name in chosen
    ]


def select_portfolio_models(cfg, aliases):
    """Extend a copy for explicit portfolio selections only. Keep the default roster fixed."""
    base = deepcopy(cfg)
    for extra in (base["turn_ablation"]["extra_models"], base["portfolio_extra_models"]):
        if base["models"].keys() & extra.keys():
            raise ValueError("Overlapping model aliases")
        base["models"].update(extra)
    requested = list(cfg["models"]) if aliases is None else aliases
    selection = select_models(base, requested)
    if len(selection) != len(requested):
        raise ValueError("Select distinct deployments")
    return base, selection


def requires_opt_in(cfg, models):
    # Open weights do not imply free inference on a collaborator's gateway.
    free = {m["model_id"] for m in cfg["models"].values() if m.get("free_oss") is True}
    return cfg["oss_only"] and any(m["model_id"] not in free for m in models)


def response_bash_override(cfg):
    """Omit this diagnostic setting entirely from ordinary study records."""
    if "response_bash_seconds" not in cfg:
        return {}
    value = cfg["response_bash_seconds"]
    if type(value) not in (float, int) or not 0 < value < math.inf:
        raise ValueError("response_bash_seconds must be finite and positive")
    return {"response_bash_seconds": value}


def set_solo(cfg):
    """A singleton portfolio has no peers or shared resources."""
    cfg["interaction_arm"] = "solo"
    cfg["comms"].update(mode="solo", unread_badge=False, minimal=False)


def minimal_comms(cfg):
    comms = cfg["comms"]
    flag = comms.get("minimal", False)
    if type(flag) is not bool or (flag and comms["mode"] != "native"):
        raise ValueError("comms.minimal must be a boolean and requires native messaging when enabled")
    return flag


def validate_limits(cfg):
    sched = cfg["scheduler"]
    response_bash_override(cfg)
    minimal_comms(cfg)
    if cfg["prompt_cache"] not in prompt_cache.MODES:
        raise ValueError(f"Expected prompt_cache in {prompt_cache.MODES}")
    for settings, keys in (
        (cfg, ("max_turns_per_agent", "max_output_tokens", "max_tool_output_chars", "max_retries", "max_attempts")),
        (sched, ("cohort_concurrency", "max_agents_per_model", "max_concurrent_agents")),
        (cfg["sandbox"], ("account_memory_default_mb", "account_memory_min_mb", "command_memory_limit_mb")),
        (cfg["comms"], ("max_read_chars",)),
        (cfg["archiving"], ("hash_workers", "concurrency")),
    ):
        for key in keys:
            if type(settings[key]) is not int or settings[key] < 1:
                raise ValueError(f"{key} must be a positive integer")
    fraction = cfg["sandbox"]["host_memory_fraction"]
    if type(fraction) not in (float, int) or not 0 < fraction <= 1:
        raise ValueError("host_memory_fraction must be in (0, 1]")
    for section, keys in (
        (cfg, ("cohort_seconds", "cohort_idle_seconds", "command_timeout_seconds", "request_timeout_seconds")),
        (sched, ("status_interval_seconds",)),
    ):
        for key in keys:
            value = section[key]
            if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{key} must be finite and positive")
    if type(cfg["max_identical_tool_turns"]) is not int or cfg["max_identical_tool_turns"] < 0:
        raise ValueError("max_identical_tool_turns must be a non-negative integer")
    for section, keys in (("archiving", ("enabled", "remove_source")), ("comms", ("unread_badge",))):
        for key in keys:
            if not isinstance(cfg[section][key], bool):
                raise ValueError(f"{section}.{key} must be a boolean")
    if not isinstance(cfg["api_base"], str):
        raise ValueError("Expected a gateway URL string")
    if cfg["api_base"]:
        url = urlparse(cfg["api_base"])
        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.query or url.fragment:
            raise ValueError("Expected an HTTP(S) API base URL without credentials, query or fragment")
        if url.port == 0:
            raise ValueError("Invalid API port")
    _validate_budget_and_gateway(cfg)
    return min(sched["max_concurrent_agents"], sched["max_agents_per_model"])


def _validate_budget_and_gateway(cfg: dict) -> tuple[int, float, dict]:
    tokens = cfg.get("max_run_tokens", 0)
    cost = cfg.get("max_run_cost_usd", 0)
    if type(tokens) is not int or type(cost) not in (int, float):
        raise ValueError("Expected an integer token limit and a numeric USD limit")
    if tokens < 0 or not math.isfinite(cost) or cost < 0:
        raise ValueError("Run limits must be finite and non-negative")
    gl = cfg["gateway_limits"]
    if not isinstance(gl, dict) or set(gl) - {"max_inflight", "initial_inflight", "rpm_limit", "tpm_limit"}:
        raise ValueError("Invalid gateway_limits settings")
    max_inf = gl.get("max_inflight")
    init_inf = gl.get("initial_inflight")
    rpm = gl.get("rpm_limit", 0)
    tpm = gl.get("tpm_limit", 0)
    if (type(max_inf) is not int or max_inf < 1
            or (init_inf is not None and (type(init_inf) is not int or init_inf < 1))
            or any(type(n) is not int or n < 0 for n in (rpm, tpm))):
        raise ValueError("Expected positive inflight limits and nonnegative integer RPM/TPM limits")
    return tokens, float(cost), gl


def make_budget(cfg: dict):
    from swarmorg.client import RequestWindow, RunBudget

    tokens, cost, gl = _validate_budget_and_gateway(cfg)
    return RunBudget(tokens, cost, gateway=RequestWindow(**gl))


def pacing(cfg: dict, model: dict) -> dict:
    return {
        "tpm_limit": model.get("tpm_limit", 0),
        "rpm_limit": model.get("rpm_limit", 0),
        "max_inflight": model.get("max_inflight", cfg["scheduler"]["max_agents_per_model"]),
    }


def make_client(cfg: dict, model: dict, key: str, budget):
    from swarmorg.client import ChatClient

    return ChatClient(
        api_base=cfg["api_base"], api_key=key, model_id=model["model_id"],
        max_retries=cfg["max_retries"], request_timeout=cfg["request_timeout_seconds"], budget=budget,
        cache_mode=cfg["prompt_cache"],
        **pacing(cfg, model),
    )
