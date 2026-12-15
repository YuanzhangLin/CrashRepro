"""
主線熔斷後：依 FUSE_REFLECT 結果判斷是否「前置依賴可解」→ 檢索 repo（可選）→ 改寫主任務（LLM）。
不調用本模組的 subprocess；由 Executor 直接 import。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

# 延遲 import crash_analyzer（run_executor 已把 repo 的 src 加入 sys.path）
_FORMAT = None
_RETRIEVE = None


def _ensure_fuse_retrieval():
    global _FORMAT, _RETRIEVE
    if _FORMAT is None:
        from crash_analyzer.fuse_repo_retrieval import (  # noqa: WPS433
            format_retrieval_for_solution_llm,
            retrieve_from_root_cause,
        )

        _FORMAT = format_retrieval_for_solution_llm
        _RETRIEVE = retrieve_from_root_cause


DEPENDENCY_GATE_SYSTEM = """你是测试调度助手。输入为「当前主线任务」和「熔断后的视觉诊断 JSON」（FUSE_REFLECT：根因、类别、截图证据等）。
判断：是否存在**用户通过在真机/系统设置里操作就能解决的前置条件**（例如未开权限、总开关关闭、依赖项灰显需先开上级选项），因而**值得消耗唯一一次「改写主线任务并重试」**的机会。

排除：纯探索不足、单纯步数耗尽但无明确依赖、仅模型点错坐标、信息不足无法判断——这些情况 eligible=false。

**只输出一个 JSON 对象**（不要 markdown），字段：
- "eligible": boolean
- "rationale": string，一句中文理由
"""


REVISE_MISSION_SYSTEM = """你是 Android 测试任务编辑。根据「原主线任务」「熔断诊断」「可选的代码/资源检索摘录」，写出**一份新的、单独可执行的完整主线任务**（中文），必须：
1. 把用户须先完成的系统/应用设置步骤**写进任务正文**（用「先…再…」顺序，可操作、可验证）。
2. 保留原任务的核心复现或探索目标。
3. 不要提「检索」「grep」「改代码」；摘录仅供你理解 `Setting` 名与逻辑。

**只输出一个 JSON 对象**（不要 markdown），字段：
- "revised_mission": string，新的完整主线任务，可贴在 Executor 上直接跑。
- "user_steps_summary": string，3～8 条用户操作的极短摘要（编号列表一行一条也可）。
"""


def _parse_json_object(raw: str) -> Dict[str, Any]:
    s = (raw or "").strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", s)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    return {}


def llm_json_chat(llm_client: Any, user: str, system: str) -> Dict[str, Any]:
    raw = llm_client.call_chat(
        user, system_prompt=system, json_mode=True, quiet=True
    )
    return _parse_json_object(raw)


def gate_eligible_for_dependency_retry(
    *,
    fuse_diagnosis: Dict[str, Any],
    main_task: str,
    llm_client: Any,
) -> tuple[bool, str]:
    payload = {
        "main_task": (main_task or "").strip(),
        "fuse_diagnosis": fuse_diagnosis,
    }
    user = (
        "请判断并只输出 JSON。\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    out = llm_json_chat(llm_client, user, DEPENDENCY_GATE_SYSTEM)
    elig = out.get("eligible")
    rationale = str(out.get("rationale") or "").strip()
    if isinstance(elig, str):
        elig = elig.strip().lower() in ("true", "1", "yes")
    return bool(elig), rationale


def revise_main_mission(
    *,
    main_task: str,
    fuse_diagnosis: Dict[str, Any],
    retrieval_excerpt: str,
    llm_client: Any,
) -> tuple[str, str]:
    payload = {
        "main_task": (main_task or "").strip(),
        "fuse_diagnosis": fuse_diagnosis,
        "retrieval_excerpt": (retrieval_excerpt or "").strip() or "（无代码检索）",
    }
    user = "请输出 JSON。\n" + json.dumps(payload, ensure_ascii=False, indent=2)
    out = llm_json_chat(llm_client, user, REVISE_MISSION_SYSTEM)
    rev = str(out.get("revised_mission") or "").strip()
    summary = str(out.get("user_steps_summary") or "").strip()
    return rev, summary


def _repo_rel_for_log(repo_root: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(repo_root.resolve()))
    except ValueError:
        return str(path)


def run_retrieval_if_repo(
    repo_root: Optional[Path],
    fuse_diagnosis: Dict[str, Any],
) -> Tuple[str, Dict[str, Any]]:
    """
    Returns (excerpt_for_llm, retrieval_summary_dict).
    ``retrieval_summary_dict`` is JSON-serializable for interaction logs.
    """
    _ensure_fuse_retrieval()
    root_cause = str(fuse_diagnosis.get("primary_cause") or "").strip()
    if not root_cause:
        return "（诊断无 primary_cause，跳过检索）", {
            "retrieval_pipeline_ran": False,
            "retrieval_skip_reason": "no_primary_cause",
            "repo_root_path": str(Path(repo_root).resolve())
            if repo_root and Path(repo_root).is_dir()
            else None,
        }
    category = str(fuse_diagnosis.get("category") or "").strip() or None
    rr = Path(repo_root).expanduser().resolve() if repo_root else None
    if not rr or not rr.is_dir():
        return "（未配置 repo_path 或非目录，跳过检索）", {
            "retrieval_pipeline_ran": False,
            "retrieval_skip_reason": "no_repo",
            "repo_root_path": str(rr) if rr else None,
        }
    res = _RETRIEVE(rr, root_cause, category=category)
    excerpt = _FORMAT(res)
    hits_preview = []
    for path, line_no, text in res.grep_hits[:16]:
        snippet = (text or "").replace("\t", " ").strip()
        if len(snippet) > 160:
            snippet = snippet[:157] + "..."
        hits_preview.append(
            {
                "file": _repo_rel_for_log(res.repo_root, path),
                "line": line_no,
                "snippet": snippet,
            }
        )
    summary: Dict[str, Any] = {
        "retrieval_pipeline_ran": True,
        "repo_root_path": str(res.repo_root),
        "fuse_diagnosis_category": category,
        "retrieval_gated": bool(res.gated),
        "retrieval_gate_reason": str(res.gate_reason or ""),
        "grep_hit_count": len(res.grep_hits),
        "read_block_count": len(res.read_blocks),
        "search_seeds_used": [
            {"needle": (n or "")[:240], "provenance": (p or "")[:240]}
            for n, p in res.seeds_used[:28]
        ],
        "grep_hits_preview": hits_preview,
        "retrieval_excerpt_chars": len(excerpt),
    }
    return excerpt, summary


def try_revise_main_mission_after_fuse(
    *,
    fuse_diagnosis: Dict[str, Any],
    main_task: str,
    repo_root: Optional[Path],
    secrets_yaml_path: str,
) -> Optional[Dict[str, Any]]:
    """
    Returns None if skip; else dict. On eligible gate pass, includes
    ``retrieval_summary`` (structured grep/seeds metadata), ``retrieval_excerpt``
    (full formatted excerpt for logs / LLM), ``revised_mission``, etc.
    """
    from llm_client import LLMClient  # noqa: WPS433

    if not secrets_yaml_path or not Path(secrets_yaml_path).is_file():
        return None
    try:
        pll = LLMClient(secrets_yaml_path)
    except (ValueError, FileNotFoundError, OSError):
        return None

    elig, rationale = gate_eligible_for_dependency_retry(
        fuse_diagnosis=fuse_diagnosis,
        main_task=main_task,
        llm_client=pll,
    )
    if not elig:
        return {
            "skipped": True,
            "eligible": False,
            "rationale": rationale,
            "retrieval_summary": {
                "retrieval_pipeline_ran": False,
                "retrieval_skip_reason": "dependency_gate_ineligible",
                "note": "门控判定不值得消耗 dependency retry，未执行代码检索",
            },
        }

    excerpt, retrieval_summary = run_retrieval_if_repo(repo_root, fuse_diagnosis)
    revised, summary = revise_main_mission(
        main_task=main_task,
        fuse_diagnosis=fuse_diagnosis,
        retrieval_excerpt=excerpt,
        llm_client=pll,
    )
    if len(revised) < 12:
        return {
            "skipped": True,
            "eligible": True,
            "rationale": rationale,
            "error": "revised_mission_too_short",
            "retrieval_summary": retrieval_summary,
            "retrieval_excerpt": excerpt,
        }
    return {
        "skipped": False,
        "eligible": True,
        "rationale": rationale,
        "retrieval_summary": retrieval_summary,
        "retrieval_excerpt": excerpt,
        "user_steps_summary": summary,
        "revised_mission": revised,
    }
