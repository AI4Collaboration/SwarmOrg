"""Provider prompt-prefix hints. Never cache or replay a model answer."""
from hashlib import sha256
import re
from urllib.parse import urlsplit
from uuid import uuid4


MODES = ("auto", "openrouter", "axonhub", "key", "off")
FIELDS = ("session_id", "prompt_cache_key", "cache_control")
AXONHUB_HEADERS = ("AH-Thread-Id", "AH-Trace-Id")


def is_openrouter(base: str) -> bool:
    url = urlsplit(base)
    return (url.scheme == "https" and url.hostname == "openrouter.ai"
            and url.port in (None, 443) and url.username is None)


def hint_fields(mode: str, base: str, catalog_id: str) -> tuple[str, ...]:
    if mode not in MODES:
        raise ValueError(f"Unknown prompt_cache mode: {mode}")
    if mode == "off":
        return ()
    if mode == "axonhub":
        return ("prompt_cache_key", *AXONHUB_HEADERS)
    if mode == "openrouter" or (mode == "auto" and is_openrouter(base)):
        # OpenRouter pins a session from the first successful request. Claude
        # additionally supports a moving breakpoint at the request level.
        if catalog_id.startswith("anthropic/"):
            return ("session_id", "cache_control")
        return ("session_id",)
    return ("prompt_cache_key",)


def new_conversation(fields: tuple[str, ...]) -> dict:
    """Call once per actor per attempt, never per HTTP send or per turn."""
    return {name: {"type": "ephemeral"} if name == "cache_control" else uuid4().hex
            for name in fields if name in FIELDS}


def routing_headers(mode: str, original: dict, sent: dict) -> dict[str, str]:
    """One user task and its tool loop per actor. Never copy a gateway's ID to another actor."""
    key = original.get("prompt_cache_key")
    if mode == "axonhub" and isinstance(key, str) and key:
        # Preserve affinity even when a strict upstream rejects the body hint.
        token = sha256(key.encode()).hexdigest()
        return {AXONHUB_HEADERS[0]: token[:32], AXONHUB_HEADERS[1]: token[32:]}
    session = original.get("session_id")
    if (mode == "openrouter" and "session_id" not in sent and isinstance(session, str)
            and re.fullmatch(r"[a-zA-Z0-9_.-]{1,256}", session)):
        return {"X-Session-Id": session}
    return {}


def rejected_fields(detail: str, sent: dict, error=None, fields=FIELDS) -> set[str]:
    """Trust a validation error's location, not keys in its echoed request body."""
    location = None
    if isinstance(error, dict):
        error = error.get("detail", error)
    if isinstance(error, list):
        return set().union(*(rejected_fields("", sent, item, fields) for item in error))
    if isinstance(error, dict):
        location = error.get("param") or error.get("loc")
        detail = " ".join(str(error.get(k, "")) for k in ("code", "type", "message", "msg"))
    elif isinstance(error, str):
        detail = error
    detail = detail.lower()
    if not any(s in detail for s in (
        "unknown", "unrecognized", "unexpected", "unsupported", "not supported",
        "not allowed", "not permitted", "extra_forbidden", "extra inputs", "additional properties",
    )):
        return set()
    if location:
        if isinstance(location, list):
            location = next((part for part in location if part != "body"), "")
        return {name for name in fields if name in sent and name == str(location).split(".")[0]}
    reason = re.split(r"\b(?:input|payload|request body|received)\s*[:=]", detail, maxsplit=1)[0]
    return {name for name in fields if name in sent and re.search(rf"\b{name}\b", reason)}
