#!/usr/bin/env python3
"""CLI: Android crash analysis with the Judge + widen/refine GUI repro loop."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from crash_analyzer.prompts import SYSTEM_PROMPT
from crash_analyzer.runner import (
    run_analysis,
    run_case_from_config,
)


def main() -> None:
    epilog = """
Examples (run from repository root; no PYTHONPATH needed — src/ is added automatically):

  Default (Judge + widen/refine repro loop ON for LLM runs; logs ./logs/repro/):
    python3 run_case.py --case anki_6145 -o outputs/anki_6145.json

""".strip()

    p = argparse.ArgumentParser(
        description="Analyze Android crash log with optional LLM.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=epilog,
    )
    p.add_argument("--case", help="Case id from --cases JSON")
    p.add_argument("--crash", type=Path, help="Path to crash log (if not using --case)")
    p.add_argument("--repo", type=Path, help="Android project root (if not using --case)")
    p.add_argument("--cases", type=Path, default=ROOT / "configs" / "cases.json")
    p.add_argument("--secrets", type=Path, default=ROOT / "configs" / "secrets.yaml")
    p.add_argument(
        "--llm-section",
        default=None,
        help="Model config section in secrets.yaml for crash analysis (default: default_llm_section or llm)",
    )
    p.add_argument("--dry-run", action="store_true", help="Parse + snippets only, no LLM")
    p.add_argument(
        "--no-enrich",
        action="store_true",
        help="Skip second-hop context (grep + res/values), stack-line windows only",
    )
    p.add_argument("--no-json-mode", action="store_true", help="Do not request JSON from API")
    p.add_argument("--hints", default="", help="Extra free-text hints for the model")
    p.add_argument("-o", "--out", type=Path, help="Write full result JSON to this path")
    p.add_argument(
        "--repro-log-dir",
        type=Path,
        default=ROOT / "logs" / "repro",
        help="Where to write JSONL transcript + result snapshot (when repro loop runs).",
    )
    p.add_argument("--repro-run-id", default=None, help="Optional run id prefix for log files")
    p.add_argument("--max-judge-rejections", type=int, default=3, help="Judge non-yes budget (default 3)")
    p.add_argument(
        "--max-retrieval-rounds",
        type=int,
        default=5,
        help="Widen+analyst refine iterations per judge rejection when --no-deep-retrieval (default 5)",
    )
    p.add_argument(
        "--no-deep-retrieval",
        action="store_true",
        help="After Judge rejection: legacy widen+refine only (no read/grep tool agent). Default is deep tool retrieval.",
    )
    p.add_argument(
        "--max-tool-steps",
        type=int,
        default=8,
        help="Max tool rounds per Judge rejection when deep retrieval is on (default 8)",
    )
    args = p.parse_args()

    enrich = not args.no_enrich
    if args.case:
        if args.dry_run:
            result = run_case_from_config(
                args.case,
                args.cases,
                llm_call=None,
                extra_hints=args.hints,
                enrich=enrich,
            )
        else:
            from llm_client import LLMClient
            from crash_analyzer.repro_orchestrator import run_repro_case_from_config

            client = LLMClient(str(args.secrets), section=args.llm_section)

            def llm_invoke(
                user_prompt: str, json_mode: bool = True, *, system_prompt: str = SYSTEM_PROMPT
            ) -> str:
                return client.call_chat(
                    user_prompt,
                    system_prompt=system_prompt,
                    json_mode=json_mode and not args.no_json_mode,
                )

            log_dir = args.repro_log_dir
            if log_dir:
                log_dir.mkdir(parents=True, exist_ok=True)
            result = run_repro_case_from_config(
                args.case,
                args.cases,
                llm_invoke,
                extra_hints=args.hints,
                enrich=enrich,
                json_mode=not args.no_json_mode,
                log_dir=log_dir,
                run_id=args.repro_run_id,
                max_judge_rejections=args.max_judge_rejections,
                max_retrieval_rounds=args.max_retrieval_rounds,
                use_deep_retrieval=not args.no_deep_retrieval,
                max_tool_steps=args.max_tool_steps,
            )
    else:
        if not args.crash or not args.repo:
            p.error("Either --case or both --crash and --repo are required")
        text = args.crash.read_text(encoding="utf-8", errors="replace")
        if args.dry_run:
            result = run_analysis(
                text, args.repo, llm_call=None, extra_hints=args.hints, enrich=enrich
            )
        else:
            from llm_client import LLMClient
            from crash_analyzer.repro_orchestrator import run_analysis_with_repro_loop

            client = LLMClient(str(args.secrets), section=args.llm_section)

            def llm_invoke(
                user_prompt: str, json_mode: bool = True, *, system_prompt: str = SYSTEM_PROMPT
            ) -> str:
                return client.call_chat(
                    user_prompt,
                    system_prompt=system_prompt,
                    json_mode=json_mode and not args.no_json_mode,
                )

            log_dir = args.repro_log_dir
            if log_dir:
                log_dir.mkdir(parents=True, exist_ok=True)
            result = run_analysis_with_repro_loop(
                text,
                args.repo.resolve(),
                llm_invoke,
                extra_hints=args.hints,
                enrich=enrich,
                json_mode=not args.no_json_mode,
                log_dir=log_dir,
                run_id=args.repro_run_id,
                max_judge_rejections=args.max_judge_rejections,
                max_retrieval_rounds=args.max_retrieval_rounds,
                use_deep_retrieval=not args.no_deep_retrieval,
                max_tool_steps=args.max_tool_steps,
            )

    if "client" in locals() and hasattr(client, "usage_summary"):
        result["usage"] = client.usage_summary()

    text_out = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text_out, encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    if not args.dry_run and isinstance(result.get("repro_loop"), dict):
        rp = result["repro_loop"]
        ld = rp.get("log_directory")
        pre = rp.get("transcript_prefix")
        why = rp.get("stopped_reason", "")
        if ld and pre:
            print(
                f"Repro-loop: stopped_reason={why!r} transcript={Path(ld) / f'{pre}_transcript.jsonl'}",
                file=sys.stderr,
            )
    print(text_out)


if __name__ == "__main__":
    main()
