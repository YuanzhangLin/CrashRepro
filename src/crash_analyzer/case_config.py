from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Mapping


_TOKEN_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def load_cases_json(path: Path) -> Dict[str, Any]:
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def case_path_vars(cases: Mapping[str, Any]) -> Dict[str, str]:
    raw = cases.get("_paths") or {}
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): str(v) for k, v in raw.items()}


def resolve_case_path(
    raw_path: str,
    *,
    path_vars: Mapping[str, str] | None = None,
    relative_base: Path | None = None,
) -> Path:
    """Resolve paths from configs/cases.json.

    Supports aliases such as {themis_root}. Old absolute paths and project-relative
    paths keep working.
    """
    text = str(raw_path or "").strip()
    vars_map = path_vars or {}

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return vars_map.get(key, match.group(0))

    text = _TOKEN_RE.sub(_replace, text)
    p = Path(text).expanduser()
    if not p.is_absolute() and relative_base is not None:
        p = relative_base / p
    return p.resolve()


def format_test_account_mission_block(case_entry: Mapping[str, Any]) -> str:
    """Build a mission appendix from cases.json ``test_account`` (email/password/login_hints)."""
    raw = case_entry.get("test_account")
    if not isinstance(raw, Mapping):
        return ""
    email = str(raw.get("email") or "").strip()
    password = raw.get("password")
    if password is None:
        password = ""
    password = str(password)
    if not email and not password:
        return ""
    lines = ["【Bench 测试账号】（来自 configs/cases.json，仅供自动化复现）"]
    if email:
        lines.append(f"邮箱：{email}")
    if password:
        lines.append(f"密码：{password}")
    hints = raw.get("login_hints")
    if isinstance(hints, Mapping):
        hint_parts: list[str] = []
        er = str(hints.get("email_resource_id") or "").strip()
        pr = str(hints.get("password_resource_id") or "").strip()
        wc = str(hints.get("widget_class") or "").strip()
        if er:
            hint_parts.append(f"邮箱框 resourceId={er}")
        if pr:
            hint_parts.append(f"密码框 resourceId={pr}")
        if wc:
            hint_parts.append(f"控件类型 {wc}")
        if hint_parts:
            lines.append("登录控件：" + "；".join(hint_parts))
    notes = str(raw.get("notes") or "").strip()
    if notes:
        lines.append(f"说明：{notes}")
    lines.append(
        "遇到登录/注册/绑定账号界面时，必须使用以上凭据完成登录，不得改用其它账号或猜测密码。"
    )
    return "\n".join(lines)


def format_external_content_fixtures_block(case_entry: Mapping[str, Any]) -> str:
    """Build a mission appendix from cases.json ``external_content_fixtures``.

    These fixtures are stable fallback content for cases that depend on volatile
    remote feeds/search results. They are intentionally case-scoped rather than
    global defaults.
    """
    raw = case_entry.get("external_content_fixtures")
    if not isinstance(raw, Mapping):
        return ""

    reason = str(raw.get("reason") or "").strip()
    usage_policy = str(raw.get("usage_policy") or "").strip()
    youtube_video_url = str(raw.get("youtube_video_url") or "").strip()

    urls: list[str] = []
    if youtube_video_url:
        urls.append(f"YouTube video URL: {youtube_video_url}")
    for key, value in raw.items():
        key_s = str(key)
        if key_s in {"reason", "usage_policy", "youtube_video_url"}:
            continue
        if key_s.endswith("_url") and isinstance(value, str) and value.strip():
            urls.append(f"{key_s}: {value.strip()}")
        elif key_s.endswith("_urls") and isinstance(value, list):
            for item in value:
                item_s = str(item).strip()
                if item_s:
                    urls.append(f"{key_s}: {item_s}")

    if not reason and not usage_policy and not urls:
        return ""

    lines = [
        "[Stable external content fixture] (from configs/cases.json; for automation fallback only)"
    ]
    if reason:
        lines.append(f"Reason: {reason}")
    lines.extend(urls)
    if usage_policy:
        lines.append(f"Usage policy: {usage_policy}")
    lines.append(
        "Use this fixture only when the original remote content, recommendation, search result, or list item is unavailable or no longer opens. Preserve the original crash-triggering semantics; do not replace content when the root cause depends on a specific URL, channel, format, playlist, or media identity."
    )
    return "\n".join(lines)
