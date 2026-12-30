"""Keep the study model independent of the name used to address a gateway deployment."""
import re


class ModelIdentityError(ValueError):
    """The gateway did not identify the intended study model."""


def response_ids(catalog_id: str) -> tuple[str, ...]:
    """An exact catalog ID or its exact provider-less name, never an opaque deployment."""
    return tuple(dict.fromkeys((catalog_id, catalog_id.rsplit("/", 1)[-1])))


_FOREIGN_FAMILIES = (
    ("openai/", re.compile(r"(?:^|[^a-z0-9])(?:openai|gpt)(?![a-z])", re.I)),
    ("glm", re.compile(r"(?:^|[^a-z0-9])(?:glm|zhipu|zai|z-ai)(?![a-z])", re.I)),
    ("qwen", re.compile(r"(?:^|[^a-z0-9])qwen(?![a-z])", re.I)),
    ("grok", re.compile(r"(?:^|[^a-z0-9])(?:x[._-]?ai|grok)(?![a-z])", re.I)),
    ("kimi", re.compile(r"(?:^|[^a-z0-9])(?:kimi|moonshot(?:ai)?)(?![a-z])", re.I)),
)


def validate_deployments(catalog: dict, deployments: dict) -> None:
    owners = {}
    providers = set()
    for alias, entry in catalog.items():
        model = entry["model_id"]
        if "/" in model:
            providers.add(model.split("/", 1)[0].casefold())
        for label in (alias, *response_ids(model)):
            if owners.setdefault(label.casefold(), alias) != alias:
                raise ValueError(f"Ambiguous catalog model name: {label}")

    for alias, target in deployments.items():
        if not isinstance(target, str) or not target or any(c.isspace() for c in target):
            raise ValueError(f"Invalid gateway deployment ID for {alias}")
        catalog_id = catalog[alias]["model_id"]
        if target == catalog_id:
            continue
        # Catch known substitutions before sending a request. An opaque name
        # cannot establish identity; its response still has to match the catalog.
        model_cf = catalog_id.casefold()
        path = target.casefold().split("/")
        if (not all(path) or (len(path) > 1 and path[0] in providers)
                or any(owners.get(part, alias) != alias for part in path)
                or any(marker not in model_cf and rx.search(target) for marker, rx in _FOREIGN_FAMILIES)):
            raise ValueError(f"Deployment for {alias} must route to {catalog_id}")
    if len({target.casefold() for target in deployments.values()}) != len(deployments):
        raise ValueError("Gateway IDs cannot collide with a different catalog entry")


def model_report(registration: dict, summary: dict) -> dict:
    """The minimum evidence needed to recheck an archive without replaying inference."""
    return {
        "alias": registration.get("model_alias"),
        "catalog_id": registration.get("catalog_id"),
        "model_id": registration.get("model"),
        "responses": sum(actor.get("responses", 0) for actor in summary.get("usage", {}).values()),
        "served_models": summary.get("served_models", {}),
    }


def check_model_report(report: dict, expected: dict | None = None) -> None:
    if not isinstance(report, dict):
        raise ModelIdentityError("Invalid model identity evidence")
    if expected is not None and any(report.get(k) != expected[k] for k in ("alias", "catalog_id", "model_id")):
        raise ModelIdentityError("Recorded catalog or deployment differs from the plan")
    catalog_id = report.get("catalog_id")
    served = report.get("served_models")
    count = report.get("responses")
    if (not isinstance(catalog_id, str) or not catalog_id or not isinstance(served, dict)
            or type(count) is not int or count <= 0):
        raise ModelIdentityError("Missing model identity evidence")
    if (len(served) != 1 or next(iter(served)) not in response_ids(catalog_id)
            or any(type(n) is not int or n != count for n in served.values())):
        raise ModelIdentityError(f"Expected {catalog_id} on all {count} responses, got {served}")
