"""
GUI reproducibility loop: Analyst → Judge → (optional widen & refine) × bounded rounds.
Writes JSONL transcripts under a configurable log directory.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from . import enrich as enrich_mod
from .parse_stack import ParsedCrash
from .prompts import SYSTEM_PROMPT, build_user_prompt
from .deep_retrieval import run_tool_assisted_refinement
from .runner import extract_json_object, gather_crash_materials, parse_llm_json_object, sanitize_llm_json_blob
from .repro_prompts import (
    JUDGE_OUTPUT_SCHEMA_JSON,
    JUDGE_SYSTEM_PROMPT,
    REFINEMENT_ANALYST_SYSTEM_APPEND,
    build_judge_user_prompt,
    build_refinement_user_prompt,
)

DEFAULT_MAX_JUDGE_REJECTIONS = 3
DEFAULT_MAX_RETRIEVAL_ROUNDS = 5


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def truncate_text(s: str, max_chars: int) -> str:
    s = (s or "").strip()
    if len(s) <= max_chars:
        return s
    return s[: max_chars - 20] + "\n…[truncated]…\n"


def _camel_case_tokens(blob: str) -> List[str]:
    hits = sorted(
        set(
            re.findall(
                r"\b[A-Z][a-z]+(?:[A-Z][a-z0-9]+)+\b",
                blob,
            )
        ),
        key=lambda x: (-len(x), x),
    )
    return hits


_LOWER_EXCLUSION_REPRO = frozenset(
    {
        "problem",
        "analysis",
        "preconditions",
        "reproducible",
        "suggestion",
        "evidence",
        "following",
        "without",
        "written",
        "normal",
        "typical",
        "steps",
        "missing",
        "locale",
        "android",
        "application",
        "settings",
        "important",
        "partial",
        "summary",
        "context",
        "snippet",
        "snippets",
    }
)


def glean_grep_needles_from_verdict(verdict: Dict[str, Any], *, max_needles: int = 12) -> List[str]:
    """
    Derive repository search needles purely from verdict JSON strings (no app-specific literals).
    """
    blob = json.dumps(verdict, ensure_ascii=False)
    out: List[str] = []
    seen: Set[str] = set()

    for nm in sorted(enrich_mod.extract_r_string_refs(blob)):
        n = f"R.string.{nm}"
        if n not in seen:
            seen.add(n)
            out.append(n)

    for tok in sorted(
        set(re.findall(r"\b[a-z][a-z0-9_]{7,}\b", blob.lower()))
    ):
        if tok in _LOWER_EXCLUSION_REPRO:
            continue
        if tok not in seen:
            seen.add(tok)
            out.append(tok)

    for cc in _camel_case_tokens(blob):
        if cc not in seen and 4 <= len(cc) <= 48:
            seen.add(cc)
            out.append(cc)

    return out[:max_needles]


def build_verdict_grep_appendix(repo_root: Path, verdict: Dict[str, Any]) -> str:
    needles = glean_grep_needles_from_verdict(verdict)
    if not needles:
        return ""
    parts = [
        "### Extra grep conditioned on Judge verdict texts (automatic; generic tokens only)\n"
    ]
    for nd in needles:
        hits = enrich_mod.grep_symbol(repo_root.resolve(), nd, max_hits=12)
        if not hits:
            continue
        parts.append(f"- Needle `{nd}` — {len(hits)} hits (capped).\n")
        for path, line_no, line in hits[:7]:
            rel = path
            try:
                rel = path.relative_to(repo_root.resolve())
            except ValueError:
                pass
            parts.append(f"  - `{rel}:{line_no}` {line[:260]}\n")
        parts.extend(enrich_mod.read_windows_for_hits(hits[:2], context=14, max_windows=2))
    return "\n".join(parts).strip()


def assemble_bundle_without_llm(
    parsed: ParsedCrash,
    frames,
    snippets,
    parsed_summary: str,
    enrich_bool: bool,
    enrich_meta: Dict[str, Any],
    snippet_context: int,
) -> Dict[str, Any]:
    return {
        "process": parsed.process,
        "exception_chain": [{"type": e[0], "message": e[1]} for e in parsed.exception_chain],
        "frames_raw": len(parsed.frames),
        "frames_filtered": [asdict(f) for f in frames],
        "parse_diagnostics": parsed.diagnostics,
        "snippets_resolved": len(snippets),
        "parsed_summary": parsed_summary,
        "enrich": enrich_bool,
        "enrich_meta": enrich_meta,
        "snippet_context": snippet_context,
    }


class TranscriptLogger:
    def __init__(self, log_dir: Optional[Path], run_prefix: str) -> None:
        self.log_dir = log_dir.resolve() if log_dir else None
        self.run_prefix = run_prefix
        if self.log_dir:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self.transcript_path = self.log_dir / f"{run_prefix}_transcript.jsonl"
            summary_path = self.log_dir / f"{run_prefix}_summary_skeleton.json"
            summary_path.write_text(
                json.dumps({"created": utc_now_iso(), "prefix": run_prefix}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    def log(self, record: Dict[str, Any]) -> None:
        if not self.log_dir:
            return
        record = dict(record)
        record.setdefault("ts", utc_now_iso())
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with self.transcript_path.open("a", encoding="utf-8") as fh:
            fh.write(line)


def _parse_analysis_json(raw: str) -> Dict[str, Any]:
    return parse_llm_json_object(raw)


def _parse_verdict_json(raw: str) -> Tuple[Dict[str, Any], bool]:
    blob = extract_json_object(raw)
    for candidate in (blob, sanitize_llm_json_blob(blob)):
        try:
            v = json.loads(candidate)
            if isinstance(v, dict) and "reproducible_from_gui" in v:
                return v, False
        except json.JSONDecodeError:
            continue
    return {
        "reproducible_from_gui": "no",
        "issues": [
            {
                "step_ref": "judge-parse",
                "problem": "Judge output was not valid JSON.",
                "suggestion_for_evidence": raw[:400],
            }
        ],
        "missing_for_repro": [],
        "notes_for_analyst": "Could not parse judge JSON; proceeding conservatively.",
        "_raw_output": raw,
    }, True


def snippet_round_context(retrieval_round: int, *, base: int = 40, step: int = 26, cap: int = 155) -> int:
    return min(base + max(1, retrieval_round) * step, cap)


LLMInvoker = Callable[..., str]


def run_analysis_with_repro_loop(
    crash_text: str,
    repo_root: Path,
    llm_invoke: LLMInvoker,
    *,
    extra_hints: str = "",
    enrich: bool = True,
    json_mode: bool = True,
    log_dir: Optional[Path] = None,
    run_id: Optional[str] = None,
    max_judge_rejections: int = DEFAULT_MAX_JUDGE_REJECTIONS,
    max_retrieval_rounds: int = DEFAULT_MAX_RETRIEVAL_ROUNDS,
    use_deep_retrieval: bool = True,
    max_tool_steps: int = 8,
    case_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    llm_invoke(user_prompt: str, json_mode=bool, *, system_prompt=str) -> str
    Judge + Analyst share the caller; discriminate via system_prompt.
    """
    run_prefix = run_id or f"repro_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"
    slog = TranscriptLogger(log_dir, run_prefix)
    slog.log(
        {
            "phase": "start",
            "max_judge_rejections": max_judge_rejections,
            "max_retrieval_rounds": max_retrieval_rounds,
            "use_deep_retrieval": use_deep_retrieval,
            "max_tool_steps": max_tool_steps,
        }
    )

    repo_root = repo_root.resolve()
    rejection_count = 0
    trace: List[Dict[str, Any]] = []

    m = gather_crash_materials(crash_text, repo_root, snippet_context=40, enrich=enrich)
    parsed_summary = m["parsed_summary"]
    snippet_block = m["snippet_block"]
    enrich_block = m["enrich_block"]
    enrich_meta_snapshot = dict(m["enrich_meta"])

    user_initial = build_user_prompt(
        parsed_summary=parsed_summary,
        snippets=snippet_block,
        enriched=enrich_block if enrich else "",
        extra_hints=extra_hints,
    )
    slog.log(
        {
            "phase": "analyst_initial",
            "prompt_preview": truncate_text(user_initial, 24000),
            "system_prompt": SYSTEM_PROMPT,
        }
    )
    raw_analysis = llm_invoke(user_initial, json_mode=json_mode, system_prompt=SYSTEM_PROMPT)
    slog.log(
        {"phase": "analyst_initial_response", "response_preview": truncate_text(raw_analysis, 48000)}
    )
    last_llm_parse_note: Optional[str] = None

    analysis = _parse_analysis_json(raw_analysis)
    n0 = analysis.pop("_parse_note", None)
    if n0:
        last_llm_parse_note = n0
    snippet_digest = truncate_text(snippet_block, 7000)

    materials_latest = m
    latest_snippet_ctx = 40

    stopped_reason = "unknown"
    last_verdict: Dict[str, Any] = {}
    deep_traces: List[List[Dict[str, Any]]] = []

    while True:
        judge_user = build_judge_user_prompt(
            parsed_summary=parsed_summary,
            analysis_json_block=json.dumps(analysis, ensure_ascii=False, indent=2),
            snippet_digest=snippet_digest,
        )
        slog.log(
            {
                "phase": "judge",
                "rejections_so_far": rejection_count,
                "prompt_preview": truncate_text(judge_user, 26000),
                "system_prompt": JUDGE_SYSTEM_PROMPT + "\nExpected JSON shape:\n" + JUDGE_OUTPUT_SCHEMA_JSON,
            }
        )
        judge_prompt_sys = (
            JUDGE_SYSTEM_PROMPT
            + "\nYou MUST respond with a single JSON object only. Keys MUST include at least:\n"
            + JUDGE_OUTPUT_SCHEMA_JSON
        )
        judge_raw = llm_invoke(judge_user, json_mode=json_mode, system_prompt=judge_prompt_sys)

        verdict, verdict_parse_failed = _parse_verdict_json(judge_raw)
        last_verdict = verdict
        verdict_flag = verdict.get("reproducible_from_gui", "no")

        slog.log(
            {
                "phase": "verdict",
                "rejections_so_far": rejection_count,
                "verdict": verdict,
                "verdict_parse_failed": verdict_parse_failed,
                "raw_preview": truncate_text(judge_raw, 48000),
            }
        )
        trace.append(
            {"rejection_count": rejection_count, "verdict": verdict_flag, "verdict_detail": verdict}
        )

        if verdict_flag == "yes":
            stopped_reason = "judge_accepted_gui_repro"
            break

        if rejection_count >= max_judge_rejections:
            stopped_reason = "max_judge_rejections_exhausted"
            break

        rejection_count += 1
        appendix_cache = ""

        if use_deep_retrieval:
            base_m = gather_crash_materials(crash_text, repo_root, snippet_context=40, enrich=enrich)
            holder: List[Optional[str]] = [last_llm_parse_note]
            analysis, materials, latest_ctx, dtrace = run_tool_assisted_refinement(
                repo_root=repo_root,
                crash_text=crash_text,
                parsed_summary=parsed_summary,
                verdict=verdict,
                previous_analysis=analysis,
                extra_hints=extra_hints,
                starting_snippet_block=base_m["snippet_block"],
                starting_enrich_block=base_m["enrich_block"],
                enrich=enrich,
                llm_invoke=llm_invoke,
                json_mode=json_mode,
                llm_parse_note_holder=holder,
                rejection_attempt=rejection_count,
                max_tool_steps=max_tool_steps,
                slog=slog,
            )
            last_llm_parse_note = holder[0]
            materials_latest = materials
            latest_snippet_ctx = latest_ctx
            enrich_meta_snapshot = dict(materials["enrich_meta"])
            snippet_digest = truncate_text(materials["snippet_block"], 7000)
            deep_traces.append(dtrace)
            n_deep = analysis.pop("_parse_note", None)
            if n_deep:
                last_llm_parse_note = n_deep
        else:
            for rr in range(1, max_retrieval_rounds + 1):
                ctx_lines = snippet_round_context(rr)
                mr = gather_crash_materials(crash_text, repo_root, snippet_context=ctx_lines, enrich=enrich)
                sn_block = mr["snippet_block"]
                en_block = mr["enrich_block"]
                appendix = ""
                if rr >= 2:
                    appendix = build_verdict_grep_appendix(repo_root, verdict)
                    if appendix != appendix_cache:
                        appendix_cache = appendix
                merged_enrich_parts: List[str] = []
                if enrich and (en_block or "").strip():
                    merged_enrich_parts.append(en_block)
                if appendix.strip():
                    merged_enrich_parts.append(appendix)
                merged_enrich = "\n\n".join(p for p in merged_enrich_parts if p.strip()).strip()

                refinement_user = build_refinement_user_prompt(
                    parsed_summary=parsed_summary,
                    snippet_block=sn_block,
                    enriched=merged_enrich,
                    extra_hints=extra_hints,
                    verdict_json_block=json.dumps(verdict, ensure_ascii=False, indent=2),
                    previous_analysis_block=json.dumps(analysis, ensure_ascii=False, indent=2),
                    iteration_label=f"reject-{rejection_count}/retrieve-{rr} (snippet_context_lines≈{ctx_lines})",
                )
                slog.log(
                    {
                        "phase": "analyst_refine",
                        "rejection_attempt": rejection_count,
                        "retrieval_round": rr,
                        "snippet_context": ctx_lines,
                        "prompt_preview": truncate_text(refinement_user, 30000),
                    }
                )
                raw_retry = llm_invoke(
                    refinement_user,
                    json_mode=json_mode,
                    system_prompt=SYSTEM_PROMPT + REFINEMENT_ANALYST_SYSTEM_APPEND,
                )
                slog.log(
                    {
                        "phase": "analyst_refine_response",
                        "rejections_so_far": rejection_count,
                        "retrieval_round": rr,
                        "response_preview": truncate_text(raw_retry, 48000),
                    }
                )
                analysis = _parse_analysis_json(raw_retry)
                n1 = analysis.pop("_parse_note", None)
                if n1:
                    last_llm_parse_note = n1
                enrich_meta_snapshot = dict(mr["enrich_meta"])
                snippet_digest = truncate_text(sn_block + "\n" + appendix, 7000)
                materials_latest = mr
                latest_snippet_ctx = ctx_lines

        # loop outer -> judge again

    final_bundle = assemble_bundle_without_llm(
        materials_latest["parsed"],
        materials_latest["frames"],
        materials_latest["snippets"],
        parsed_summary=materials_latest["parsed_summary"],
        enrich_bool=enrich,
        enrich_meta=enrich_meta_snapshot,
        snippet_context=latest_snippet_ctx,
    )
    final_bundle["llm"] = analysis
    if last_llm_parse_note:
        final_bundle["llm_parse_note"] = last_llm_parse_note
    final_bundle["repro_loop"] = {
        "stopped_reason": stopped_reason,
        "judge_rejections_used": rejection_count,
        "max_judge_rejections": max_judge_rejections,
        "max_retrieval_rounds_per_pass": max_retrieval_rounds,
        "last_verdict": last_verdict,
        "trace": trace,
        "log_directory": str(slog.log_dir) if slog.log_dir else None,
        "transcript_prefix": run_prefix if slog.log_dir else None,
        "rules": {"exit_on_verdict_yes_only": True, "partial_requires_refine": True},
        "use_deep_retrieval": use_deep_retrieval,
        "max_tool_steps": max_tool_steps,
        "deep_retrieval_traces": deep_traces,
    }
    if case_meta:
        final_bundle["_case_sidecar"] = case_meta

    slog.log(
        {
            "phase": "complete",
            "stopped_reason": stopped_reason,
            "exhausted_rejection_budget": stopped_reason == "max_judge_rejections_exhausted",
        }
    )
    if slog.log_dir:
        bundle_path = slog.log_dir / f"{run_prefix}_result_bundle.json"
        bundle_path.write_text(
            json.dumps(final_bundle, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )

    return final_bundle


def run_repro_case_from_config(
    case_id: str,
    cases_path: Path,
    llm_invoke: LLMInvoker,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Load case JSON entry and run GUI-repro loop."""
    from .case_config import case_path_vars, load_cases_json, resolve_case_path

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
    extra_kw = dict(kwargs)
    hints = extra_kw.pop("extra_hints", "") or ""
    if meta:
        hints = (hints + "\n" if hints else "") + "Case metadata:\n" + json.dumps(
            meta, ensure_ascii=False, indent=2
        )

    case_side = dict(meta)
    case_side["case_id"] = case_id

    out = run_analysis_with_repro_loop(
        text,
        repo_path,
        llm_invoke,
        extra_hints=hints,
        case_meta=case_side,
        **extra_kw,
    )
    out["case_id"] = case_id
    out["crash_path"] = str(crash_path)
    out["repo_path"] = str(repo_path)
    return out
