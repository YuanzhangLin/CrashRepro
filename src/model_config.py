from __future__ import annotations

from typing import Any, Dict, Optional


def resolve_model_section(
    secrets: Dict[str, Any],
    *,
    section: Optional[str],
    default_section_key: str,
    fallback_section: str,
) -> str:
    selected = (section or "").strip() or str(secrets.get(default_section_key) or "").strip()
    return selected or fallback_section


def load_model_config(
    secrets: Dict[str, Any],
    *,
    section: Optional[str],
    default_section_key: str,
    fallback_section: str,
) -> tuple[str, Dict[str, Any]]:
    selected = resolve_model_section(
        secrets,
        section=section,
        default_section_key=default_section_key,
        fallback_section=fallback_section,
    )
    cfg = secrets.get(selected)
    if not isinstance(cfg, dict):
        available = ", ".join(k for k, v in secrets.items() if isinstance(v, dict))
        raise ValueError(
            f"Model config section {selected!r} not found. "
            f"Available model sections: {available or '(none)'}"
        )
    return selected, cfg
