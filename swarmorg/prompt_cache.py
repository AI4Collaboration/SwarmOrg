"""Provider prompt-prefix hints. Never cache or replay a model answer."""
import re
from urllib.parse import urlsplit
from uuid import uuid4


MODES = ("auto", "openrouter", "key", "off")
FIELDS = ("session_id", "prompt_cache_key", "cache_control")


def is_openrouter(base: str) -> bool:
    url = urlsplit(base)
    return (url.scheme == "https" and url.hostname == "openrouter.ai"
            and url.port in (None, 443) and url.username is None)


def hint_fields(mode: str, base: str, catalog_id: str) -> tuple[str, ...]:
    if mode not in MODES:
        raise ValueError(f"Unknown prompt_cache mode: {mode}")
    if mode == "off":
        return ()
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
            for name in fields}


def rejected_fields(detail: str, sent: dict) -> set[str]:
    """Only drop explicitly rejected hints that were present on this request."""
    if not any(s in detail for s in (
        "unknown", "unrecognized", "unexpected", "unsupported", "not supported",
        "not allowed", "not permitted", "extra_forbidden", "additional properties",
    )):
        return set()
    return {name for name in FIELDS if name in sent and re.search(rf"\b{name}\b", detail)}
