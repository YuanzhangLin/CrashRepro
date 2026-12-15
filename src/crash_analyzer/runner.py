from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .case_config import case_path_vars, load_cases_json, resolve_case_path
from .enrich import enrich_context
from .locate_source import collect_snippets
from .parse_stack import ParsedCrash, filter_frames, parse_android_crash
from .prompts import build_user_prompt


def gather_crash_materials(
    crash_text: str,
    repo_root: Path,
    *,
    snippet_context: int = 40,
    enrich: bool = True,
) -> Dict[str, Any]:
    """
    Parse crash, resolve snippets (variable line window), optional enrich — shared by single-pass
    and repro-loop widening.
    """
    parsed = parse_android_crash(crash_text)
    frames = filter_frames(parsed.frames)
    snippets = collect_snippets(repo_root, frames, context=snippet_context)
    parsed_summary = _format_parsed_summary(parsed, frames)

    parts: List[str] = []
    for fr, path, snip in snippets:
        parts.append(
            f"### {fr.class_name}.{fr.method_name} — {path}:{fr.line}\n```java\n{snip}\n```\n"
        )
    snippet_block = "\n".join(parts) if parts else "(No source files resolved; check repo_path.)"

    enrich_block = ""
    enrich_meta: Dict[str, Any] = {}
    if enrich and snippets:
        enrich_block, enrich_meta = enrich_context(repo_root, snippets)
    elif not enrich:
        enrich_meta = {"skipped": True}

    return {
        "parsed": parsed,
        "frames": frames,
        "snippets": snippets,
        "parsed_summary": parsed_summary,
        "snippet_block": snippet_block,
        "enrich_block": enrich_block if enrich else "",
        "enrich_meta": enrich_meta,
        "enrich_on": enrich,
    }


def extract_json_object(text: str) -> str:
    """Strip optional ```json fences and extract first JSON object."""
    t = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", t)
    if m:
        t = m.group(1).strip()
    start = t.find("{")
    end = t.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return t
    return t[start : end + 1]


_INNER_LATIN_QUOTE_AFTER_CJK = re.compile(
    r'(?<=[\u4e00-\u9fff\uFF08])"([A-Za-z][A-Za-z0-9_]*)"'
)
_BACKTICK_CODE_SPAN = re.compile(r"`([^`]*\"[^`]*)`")


def sanitize_llm_json_blob(blob: str) -> str:
    """
    Models often emit Chinese text with nested emphasis like 不包含"Front"（… inside a JSON
    string without escaping quotes; escape those inner ASCII-quoted Latin identifiers.
    """
    blob = _BACKTICK_CODE_SPAN.sub(
        lambda m: "`" + m.group(1).replace('\\"', '"').replace('"', '\\"') + "`",
        blob,
    )
    return _INNER_LATIN_QUOTE_AFTER_CJK.sub(lambda m: '\\"' + m.group(1) + '\\"', blob)


def parse_llm_json_object(raw: str) -> Dict[str, Any]:
    blob = extract_json_object(raw)
    try:
        return json.loads(blob)
    except json.JSONDecodeError as e_first:
        fixed = sanitize_llm_json_blob(blob)
        if fixed != blob:
            try:
                out = json.loads(fixed)
                out["_parse_note"] = "sanitized_nested_ascii_quotes_in_json_strings"
                return out
            except json.JSONDecodeError as e_second:
                return {
                    "raw_model_output": raw,
                    "parse_error": "JSON decode failed",
                    "parse_error_detail": str(e_second),
                    "sanitized_attempt_failed": True,
                }
        return {
            "raw_model_output": raw,
            "parse_error": "JSON decode failed",
            "parse_error_detail": str(e_first),
        }


def run_analysis(
    crash_text: str,
    repo_root: Path,
    *,
    llm_call: Optional[Callable[..., str]] = None,
    json_mode: bool = True,
    extra_hints: str = "",
    enrich: bool = True,
    snippet_context: int = 40,
    precomputed: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Parse crash, locate sources, optionally call LLM.
    If llm_call is None, returns a dry-run bundle (no LLM).
    If precomputed is the dict returned by gather_crash_materials for the same inputs, skips re-parse.
    """
    if precomputed is not None:
        m = precomputed
        parsed = m["parsed"]
        frames = m["frames"]
        snippets = m["snippets"]
        parsed_summary = m["parsed_summary"]
        snippet_block = m["snippet_block"]
        enrich_block = m["enrich_block"]
        enrich_meta = m["enrich_meta"]
    else:
        m = gather_crash_materials(
            crash_text, repo_root, snippet_context=snippet_context, enrich=enrich
        )
        parsed = m["parsed"]
        frames = m["frames"]
        snippets = m["snippets"]
        parsed_summary = m["parsed_summary"]
        snippet_block = m["snippet_block"]
        enrich_block = m["enrich_block"]
        enrich_meta = m["enrich_meta"]

    bundle: Dict[str, Any] = {
        "process": parsed.process,
        "exception_chain": [{"type": e[0], "message": e[1]} for e in parsed.exception_chain],
        "frames_raw": len(parsed.frames),
        "frames_filtered": [asdict(f) for f in frames],
        "parse_diagnostics": parsed.diagnostics,
        "snippets_resolved": len(snippets),
        "parsed_summary": parsed_summary,
        "enrich": enrich,
        "enrich_meta": enrich_meta,
        "snippet_context": snippet_context,
    }

    if llm_call is None:
        bundle["llm"] = None
        bundle["note"] = "dry-run: no LLM call"
        bundle["enriched_context_preview"] = enrich_block[:8000] if enrich_block else ""
        return bundle

    user_prompt = build_user_prompt(
        parsed_summary=parsed_summary,
        snippets=snippet_block,
        enriched=enrich_block if enrich else "",
        extra_hints=extra_hints,
    )
    raw = llm_call(user_prompt, json_mode=json_mode)
    analysis = parse_llm_json_object(raw)
    note = analysis.pop("_parse_note", None)
    if note:
        bundle["llm_parse_note"] = note
    bundle["llm"] = analysis
    return bundle


def _format_parsed_summary(parsed: ParsedCrash, frames: List) -> str:
    lines = []
    if parsed.process:
        lines.append(f"Process: {parsed.process}")
    for exc, msg in parsed.exception_chain:
        lines.append(f"Exception: {exc}: {msg}")
    lines.append("--- Frames (filtered, top app) ---")
    for fr in frames:
        lines.append(f"  at {fr.qualifier}({fr.file}:{fr.line})")
    return "\n".join(lines)


def run_case_from_config(
    case_id: str,
    cases_path: Path,
    *,
    llm_call: Optional[Callable[..., str]] = None,
    json_mode: bool = True,
    extra_hints: str = "",
    enrich: bool = True,
) -> Dict[str, Any]:
    data = load_cases_json(cases_path)
    if case_id not in data:
        raise KeyError(f"Unknown case '{case_id}'. Keys: {list(data.keys())[:20]}...")
    entry = data[case_id]
    path_vars = case_path_vars(data)
    base = cases_path.resolve().parent.parent
    crash_path = resolve_case_path(
        entry["crash_path"], path_vars=path_vars, relative_base=base
    )
    repo_path = resolve_case_path(
        entry["repo_path"], path_vars=path_vars, relative_base=base
    )
    if not crash_path.is_file():
        raise FileNotFoundError(f"crash_path not found: {crash_path}")
    if not repo_path.is_dir():
        raise FileNotFoundError(f"repo_path not found: {repo_path}")

    text = crash_path.read_text(encoding="utf-8", errors="replace")
    meta = {k: v for k, v in entry.items() if k not in ("crash_path", "repo_path")}
    hints = extra_hints
    if meta:
        hints = (hints + "\n" if hints else "") + "Case metadata:\n" + json.dumps(
            meta, ensure_ascii=False, indent=2
        )

    result = run_analysis(
        text,
        repo_path,
        llm_call=llm_call,
        json_mode=json_mode,
        extra_hints=hints,
        enrich=enrich,
    )
    result["case_id"] = case_id
    result["crash_path"] = str(crash_path)
    result["repo_path"] = str(repo_path)
    return result

