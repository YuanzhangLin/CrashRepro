"""
After Judge rejection: goal-directed read/grep tools with deterministic execution.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import enrich as enrich_mod
from .prompts import SYSTEM_PROMPT
from .repro_prompts import (
    DEEP_TOOL_AGENT_SYSTEM,
    REFINEMENT_ANALYST_SYSTEM_APPEND,
    build_refinement_user_prompt,
)
from .runner import gather_crash_materials, parse_llm_json_object

LLMInvoker = Callable[..., str]

DEFAULT_MAX_TOOL_STEPS = 8
DEFAULT_MAX_CALLS_PER_STEP = 4
MAX_READ_LINE_SPAN = 180
# DashScope qwen-max rejects inputs above ~30720 chars (system + user combined).
MAX_ACCUMULATED_EVIDENCE_CHARS = 18_000
MAX_TOOL_USER_MSG_CHARS = 27_000



def truncate(msg: str, n: int) -> str:
    msg = (msg or "").strip()
    if len(msg) <= n:
        return msg
    return msg[: n - 30] + "\n...[truncated]...\n"


def _cap_accumulated_evidence(block: str) -> str:
    """Keep deep-tool prompts within provider input limits."""
    text = (block or "").strip()
    if len(text) <= MAX_ACCUMULATED_EVIDENCE_CHARS:
        return text
    keep = MAX_ACCUMULATED_EVIDENCE_CHARS - 80
    return (
        "### Tool + evidence (earlier results truncated)\n"
        + text[-keep:]
    )


def _safe_resolve_under_repo(repo_root: Path, rel: str) -> Path:
    rel = rel.replace("\\", "/").strip().lstrip("/")
    if ".." in rel.split("/"):
        raise ValueError("path must not contain ..")
    base = repo_root.resolve()
    target = (base / rel).resolve()
    if base != target and not str(target).startswith(str(base) + os.sep):
        raise ValueError("path escapes repo root")
    return target


def _read_lines_snippet(repo_root: Path, rel: str, start_line: int, end_line: int) -> str:
    p = _safe_resolve_under_repo(repo_root, rel)
    if not p.is_file():
        return f"[tool error] Not a file: {rel}"
    suf = p.suffix.lower()
    if suf not in {".java", ".kt", ".kts", ".xml", ".gradle", ".md", ".properties", ".pro", ".txt"}:
        return f"[tool error] Unsupported suffix for read {rel!r}"
    span = end_line - start_line + 1
    if span > MAX_READ_LINE_SPAN or span < 1:
        return f"[tool error] Line span must be 1..{MAX_READ_LINE_SPAN} inclusive"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    lo = max(1, start_line)
    hi = min(len(lines), end_line)
    if lo > hi:
        return f"[tool error] Invalid range {start_line}-{end_line} (file has {len(lines)} lines)"
    buf = [f"### read_file `{rel}` lines {lo}-{hi}\n```"]
    for i in range(lo - 1, hi):
        buf.append(f"{i + 1:5d} | {lines[i]}")
    buf.append("```\n")
    return "\n".join(buf)


def _grep_snippet(repo_root: Path, needle: str, max_hits: int) -> str:
    if not needle or len(needle) > 200:
        return "[tool error] empty or needle too long"
    hits = enrich_mod.grep_symbol(
        repo_root.resolve(), needle, max_hits=max(5, min(max_hits, 30))
    )
    if not hits:
        return f"### grep `{needle[:80]!r}`\n(no hits under src/)\n"
    parts = [f"### grep `{needle[:120]!r}` ({len(hits)} hits, capped)\n"]
    for path, line_no, line in hits[:max_hits]:
        rel = path
        try:
            rel = path.relative_to(repo_root.resolve())
        except ValueError:
            pass
        parts.append(f"- `{rel}:{line_no}` {line[:300]}\n")
    return "".join(parts)


def _execute_tool(repo_root: Path, call: Dict[str, Any]) -> str:
    name = (call.get("tool") or call.get("name") or "").strip().lower()
    try:
        if name in ("read_file", "read", "snippet"):
            rel = call.get("path") or call.get("file")
            if not rel:
                return "[tool error] missing path"
            lo = int(call.get("start_line") or call.get("line_start") or 1)
            hi = int(call.get("end_line") or call.get("line_end") or lo + 50)
            return _read_lines_snippet(repo_root, str(rel), lo, hi)
        if name in ("grep", "search"):
            needle = call.get("needle") or call.get("pattern") or ""
            mh = int(call.get("max_hits") or 15)
            return _grep_snippet(repo_root, str(needle), mh)
    except (TypeError, ValueError) as e:
        return f"[tool error] {e}"
    return f"[tool error] unknown tool {name!r}"


def _extract_step_payload(d: Dict[str, Any]) -> Tuple[bool, List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    if d.get("submit") is True or d.get("status") == "final" or d.get("action") == "submit":
        anal = d.get("revised_analysis") or d.get("analysis") or d.get("final_analysis")
        if isinstance(anal, dict) and ("summary" in anal or "root_cause" in anal):
            return True, [], anal
    tc = d.get("tool_calls") or d.get("calls") or []
    if not isinstance(tc, list):
        tc = []
    return False, tc, None


def run_tool_assisted_refinement(
    *,
    repo_root: Path,
    crash_text: str,
    parsed_summary: str,
    verdict: Dict[str, Any],
    previous_analysis: Dict[str, Any],
    extra_hints: str,
    starting_snippet_block: str,
    starting_enrich_block: str,
    enrich: bool,
    llm_invoke: LLMInvoker,
    json_mode: bool,
    llm_parse_note_holder: List[Optional[str]],
    rejection_attempt: int,
    max_tool_steps: int = DEFAULT_MAX_TOOL_STEPS,
    max_calls_per_step: int = DEFAULT_MAX_CALLS_PER_STEP,
    slog: Optional[Any] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], int, List[Dict[str, Any]]]:
    """
    Returns (analysis_dict, gather_materials_dict, latest_snippet_context, deep_trace).
    """
    repo_root = repo_root.resolve()
    accumulated = (
        "### Baseline stack snippets (from crash)\n"
        + starting_snippet_block
        + "\n\n### Baseline cross-repo context\n"
        + (starting_enrich_block.strip() or "(none)")
        + "\n"
    )

    tool_system = (
        DEEP_TOOL_AGENT_SYSTEM
        + "\n\n## Full output schema when submit=true\n"
        + "(same field meanings as standard analyst JSON; one object only.)\n"
    )

    deep_trace: List[Dict[str, Any]] = []
    last_analysis: Optional[Dict[str, Any]] = None

    for step in range(1, max_tool_steps + 1):
        user_msg = f"""## Judge verdict (must address)
{json.dumps(verdict, ensure_ascii=False, indent=2)}

## Previous analysis JSON
{json.dumps(previous_analysis, ensure_ascii=False, indent=2)}

## Parsed stack
{parsed_summary}

## Optional hints
{extra_hints.strip() or "(none)"}

## Tool + evidence accumulated so far (read-only below)
{accumulated}

## Instruction
You are on tool step {step}/{max_tool_steps} (rejection wave {rejection_attempt}). Either call tools to gather missing context, or set submit=true with a complete revised_analysis object.
"""
        user_msg = truncate(user_msg, MAX_TOOL_USER_MSG_CHARS)
        if slog:
            slog.log(
                {
                    "phase": "deep_tool_round",
                    "rejection_attempt": rejection_attempt,
                    "step": step,
                    "user_preview": truncate(user_msg, 26_000),
                }
            )

        raw = llm_invoke(user_msg, json_mode=json_mode, system_prompt=tool_system)
        if slog:
            slog.log(
                {
                    "phase": "deep_tool_response",
                    "rejection_attempt": rejection_attempt,
                    "step": step,
                    "response_preview": truncate(raw, 48_000),
                }
            )

        parsed = parse_llm_json_object(raw)
        if parsed.get("parse_error"):
            deep_trace.append({"step": step, "parse_error": True})
            accumulated += (
                "\n[system] Your reply was not valid JSON. Output one JSON object only (thought, submit, tool_calls, revised_analysis).\n"
            )
            continue

        note = parsed.pop("_parse_note", None)
        if note:
            llm_parse_note_holder[0] = note

        is_sub, calls, anal = _extract_step_payload(parsed)
        deep_trace.append(
            {
                "step": step,
                "thought": parsed.get("thought"),
                "submit": is_sub,
                "tool_call_count": len(calls) if calls else 0,
            }
        )

        if is_sub and anal:
            last_analysis = anal
            break

        if calls:
            for i, c in enumerate(calls[:max_calls_per_step]):
                if not isinstance(c, dict):
                    continue
                out = _execute_tool(repo_root, c)
                accumulated += f"\n--- tool result {step}.{i + 1} ({c.get('tool')}) ---\n{out}\n"
                accumulated = _cap_accumulated_evidence(accumulated)
                deep_trace[-1].setdefault("tool_executed", []).append(
                    str(c.get("tool") or c.get("name") or "?")
                )

        if is_sub and not anal:
            accumulated += "\n[system] submit=true but revised_analysis missing or invalid keys. Fix or continue with tools.\n"

        if not calls and not is_sub:
            accumulated += "\n[system] Need tool_calls or submit with revised_analysis.\n"

    if last_analysis is None:
        refinement_user = build_refinement_user_prompt(
            parsed_summary=parsed_summary,
            snippet_block=starting_snippet_block,
            enriched=starting_enrich_block
            + "\n\n### Extra evidence from deep tool passes\n"
            + accumulated,
            extra_hints=extra_hints,
            verdict_json_block=json.dumps(verdict, ensure_ascii=False, indent=2),
            previous_analysis_block=json.dumps(previous_analysis, ensure_ascii=False, indent=2),
            iteration_label=f"reject-{rejection_attempt}/deep-fallback",
        )
        if slog:
            slog.log({"phase": "deep_tool_fallback_refinement", "prompt_len": len(refinement_user)})
        raw_fb = llm_invoke(
            refinement_user,
            json_mode=json_mode,
            system_prompt=SYSTEM_PROMPT + REFINEMENT_ANALYST_SYSTEM_APPEND,
        )
        last_analysis = parse_llm_json_object(raw_fb)
        if last_analysis.get("parse_error"):
            last_analysis = {
                "summary": "(deep fallback parse failed)",
                "root_cause": "",
                "stack_role": "",
                "preconditions": [],
                "user_repro_steps": [],
                "confidence": "low",
                "uncertainties": [str(last_analysis.get("raw_model_output", ""))[:2000]],
            }
        n2 = last_analysis.pop("_parse_note", None)
        if n2:
            llm_parse_note_holder[0] = n2
        deep_trace.append({"step": "fallback_refinement", "used": True})

    latest_ctx = min(120, 40 + rejection_attempt * 25)
    materials = gather_crash_materials(
        crash_text,
        repo_root,
        snippet_context=latest_ctx,
        enrich=enrich,
    )

    assert last_analysis is not None
    return last_analysis, materials, latest_ctx, deep_trace

