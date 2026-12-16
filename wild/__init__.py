"""HearthPilot Wild Mode Layer 1: hsdata catalog, semantic expansion, cost guard, and LLM client."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "CostGuard": ("wild.cost_guard", "CostGuard"),
    "HsdataCatalog": ("wild.hsdata_catalog", "HsdataCatalog"),
    "clean_card_text": ("wild.hsdata_catalog", "clean_card_text"),
    "decode_deckstring": ("wild.hsdata_catalog", "decode_deckstring"),
    "resolve_hsdata_dir": ("wild.hsdata_catalog", "resolve_hsdata_dir"),
    "CostGuardTrippedError": ("wild.llm_client", "CostGuardTrippedError"),
    "LLMCancelledError": ("wild.llm_client", "LLMCancelledError"),
    "LLMClientError": ("wild.llm_client", "LLMClientError"),
    "WildLLMClient": ("wild.llm_client", "WildLLMClient"),
    "extract_json_object": ("wild.llm_client", "extract_json_object"),
    "load_dotenv": ("wild.llm_client", "load_dotenv"),
    "redact_secrets": ("wild.llm_client", "redact_secrets"),
    "sanitize_player_names": ("wild.llm_client", "sanitize_player_names"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(import_module(mod_name), attr_name)
    globals()[name] = value
    return value
