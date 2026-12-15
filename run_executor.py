#!/usr/bin/env python3
"""CLI: drive `executor/core.Executor` (ADB + screenshot + VLM in PhoneAgent).

默认每步注入 uiautomator 无障碍树作为 UI 语义地图；纯截图请传 ``--no-ui-semantic-map`` 或 ``EXECUTOR_USE_UI_SEMANTIC_MAP=0``。

This is **not** Open-AutoGLM: actions are parsed by ``executor/device/android.py`` and sent via adb.
Configure the vision model with ``default_vlm_section`` in ``configs/secrets.yaml`` (default: qwen-vl-max).

With ``--case``, a **preflight** phase runs first (needs ``llm:`` in secrets): assumes **empty app user data**,
fills implicit setup (e.g. create entries with images) before the original repro narrative. Use ``--no-preflight`` to skip.
If the case entry has ``repo_path``, a **main-task fuse** may trigger an optional **dependency retry** (same ``llm:``):
LLM gate + repo retrieval + revised mission, **at most once per run**.

默认对含 ``&`` / 非 ASCII 的文本使用 **ADB Keyboard**（``ADB_INPUT_B64``）；设备需安装并启用该 IME。
关闭：``--no-adb-keyboard`` 或 ``EXECUTOR_USE_ADB_KEYBOARD=0``。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
for _p in (ROOT, SRC):
    sp = str(_p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from executor.core import Executor
from executor.mission_preflight import run_mission_preflight
from model_config import load_model_config
from crash_analyzer.case_config import (
    case_path_vars,
    format_external_content_fixtures_block,
    format_test_account_mission_block,
    load_cases_json,
    resolve_case_path,
)
from crash_analyzer.runner import parse_llm_json_object


def _package_from_summary(text: str) -> str:
    m = re.search(r"(?im)^(?:[^\n]*\s)?Process:\s*([^\s,]+)", text)
    return (m.group(1).strip() if m else "") or ""


def _outer_java_class_from_frame(fr: dict) -> str:
    c = ((fr.get("class_name") or "").strip()).split("$")[0]
    if c:
        return c
    q = ((fr.get("qualifier") or "").strip()).split("(")[0]
    pts = q.split(".")
    while pts and pts[-1][:1].islower():
        pts.pop()
    return ".".join(pts) if pts else ""


def _infer_package_when_process_missing(analysis: dict) -> tuple[str, bool]:
    """当 JSON 没有 process（null/空）时，从 parsed_summary 或 com.* 首帧估计包名（粗粒度）。"""
    p = _package_from_summary(analysis.get("parsed_summary") or "")
    if p:
        return p, False
    for fr in analysis.get("frames_filtered") or []:
        jc = _outer_java_class_from_frame(fr)
        parts = jc.split(".")
        if len(parts) >= 4 and parts[0] in ("com", "org", "net", "io"):
            return ".".join(parts[:3]), True
    return "", False


def _effective_llm_block(data: dict) -> dict:
    llm = data.get("llm") or {}
    if any(
        llm.get(k)
        for k in ("summary", "root_cause", "preconditions", "user_repro_steps")
    ):
        return llm
    raw = str(llm.get("raw_model_output") or "").strip()
    if raw:
        parsed = parse_llm_json_object(raw)
        if not parsed.get("parse_error"):
            return parsed
    return llm


def _task_text_from_analysis(data: dict) -> str:
    """Build mission text from `run_case.py` output JSON."""
    llm = _effective_llm_block(data)
    lines: list[str] = []
    if summary := (llm.get("summary") or "").strip():
        lines.append(summary)
    if rc := (llm.get("root_cause") or "").strip():
        lines.append(f"根因概要：{rc}")
    pre = llm.get("preconditions") or []
    if pre:
        lines.append("前提：" + "；".join(str(x) for x in pre[:8]))
    steps = llm.get("user_repro_steps") or []
    if steps:
        numbered = "; ".join(f"{i}. {s}" for i, s in enumerate(steps[:25], start=1))
        lines.append(f"复现步骤：{numbered}")
    if unc := llm.get("uncertainties"):
        lines.append(
            "注意：" + "；".join(str(x) for x in unc[:5]),
        )
    if not lines:
        return (
            "在应用中按与该 crash 相关的常见路径交互，尝试触发与堆栈一致的界面与操作。"
            f"\n(case 来自分析报告；若为空请先运行 run_case.py 生成结构化 llm 字段。) "
        )
    return "\n".join(lines)


def _task_text_from_analysis_v2(data: dict) -> str:
    """Build structured mission text from the analysis JSON for execution/mutation."""
    llm = _effective_llm_block(data)
    lines: list[str] = []

    if summary := (llm.get("summary") or "").strip():
        lines.extend(["【Crash Summary｜崩溃现象】", summary])
    if root_cause := (llm.get("root_cause") or "").strip():
        lines.extend(["", "【Root Cause｜根因逻辑】", root_cause])
    if stack_role := (llm.get("stack_role") or "").strip():
        lines.extend(["", "【Stack Role｜关键堆栈角色】", stack_role])

    preconditions = llm.get("preconditions") or []
    if preconditions:
        lines.extend(["", "【Preconditions｜触发前置条件】"])
        lines.extend(f"{i}. {item}" for i, item in enumerate(preconditions[:8], start=1))

    repro_steps = llm.get("user_repro_steps") or []
    if repro_steps:
        lines.extend(["", "【User Repro Steps｜GUI 复现路径假设】"])
        lines.extend(f"{i}. {item}" for i, item in enumerate(repro_steps[:25], start=1))

    if confidence := (llm.get("confidence") or "").strip():
        lines.extend(["", "【Confidence｜静态推断置信度】", confidence])

    uncertainties = llm.get("uncertainties") or []
    if uncertainties:
        lines.extend(["", "【Uncertainties｜仍需执行阶段探索的不确定条件】"])
        lines.extend(f"{i}. {item}" for i, item in enumerate(uncertainties[:5], start=1))

    if not lines:
        return (
            "在应用中按与该 crash 相关的常见路径交互，尝试触发与堆栈一致的界面与操作。\n"
            "(case 来自分析报告；若为空请先运行 run_case.py 生成结构化 llm 字段。)"
        )
    return "\n".join(lines)


def _condition_anchors_from_analysis(data: dict | None) -> dict:
    """Extract high-priority crash-condition anchors for mutation planning.

    This is intentionally deterministic: the first-stage analyzer already
    produced structured fields, so the executor should preserve them instead
    of asking another model to rediscover the same conditions from prose.
    """
    if not data:
        return {}
    llm = _effective_llm_block(data)

    summary = str(llm.get("summary") or "").strip()
    root_cause = str(llm.get("root_cause") or "").strip()
    stack_role = str(llm.get("stack_role") or "").strip()
    preconditions = [str(x).strip() for x in (llm.get("preconditions") or []) if str(x).strip()]
    repro_steps = [str(x).strip() for x in (llm.get("user_repro_steps") or []) if str(x).strip()]
    uncertainties = [str(x).strip() for x in (llm.get("uncertainties") or []) if str(x).strip()]

    blob = "\n".join([summary, root_cause, stack_role, *preconditions, *repro_steps])
    key_tokens: list[str] = []
    key_objects: list[str] = []
    for token in re.findall(r"[A-Za-z_][A-Za-z0-9_$.#:/-]{2,}", blob):
        if any(mark in token for mark in ("Exception", "Error", "Activity", "Fragment", "Preference", "KEY_", "R.")):
            key_tokens.append(token)
        if "." in token or "/" in token or "#" in token:
            key_objects.append(token)
    key_tokens.extend(re.findall(r"[A-Za-z_][A-Za-z0-9_]*(?:Exception|Error)", blob))
    key_tokens.extend(re.findall(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", blob))
    key_tokens.extend(re.findall(r"\b(?:KEY|R)\.[A-Za-z0-9_$.]+|\bKEY_[A-Za-z0-9_]+", blob))

    lowered = blob.lower()
    env_conditions: list[str] = []
    if any(k in lowered for k in ("network", "dns", "host", "unknownhost", "m.facebook.com", "联网", "网络")):
        env_conditions.append("network_or_dns")
    if any(k in blob for k in ("首次启动", "空数据", "清除数据", "未登录", "SharedPreferences", "缓存", "登录状态")):
        env_conditions.append("fresh_or_reset_app_state")
    if any(k in lowered for k in ("permission", "grant", "deny", "权限", "授权", "拒绝")):
        env_conditions.append("permission")
    if any(k in lowered for k in ("location", "gps", "定位")):
        env_conditions.append("location")
    if any(k in lowered for k in ("server", "sync", "download", "upload", "login", "account", "服务器", "同步", "下载", "上传", "登录", "账号")):
        env_conditions.append("server_or_account")

    anchors = {
        "source": "outputs_analysis_llm",
        "summary": summary,
        "root_cause": root_cause,
        "stack_role": stack_role,
        "must_preserve": key_tokens[:40],
        "must_establish_or_mutate": preconditions,
        "trigger_operations": repro_steps,
        "key_objects": key_objects[:40],
        "environment_conditions": env_conditions,
        "uncertainties": uncertainties,
    }
    for key, value in list(anchors.items()):
        if isinstance(value, list):
            anchors[key] = list(dict.fromkeys(x for x in value if x))
    return anchors


def main() -> None:
    p = argparse.ArgumentParser(
        description="Run on-device GUI loop: VLM proposes do(Tap/...) → adb executes.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument(
        "--case",
        help="Case id: load configs/cases.json & outputs/<case>.json；包名优先 --package，其次 cases 的 \"package\"，再 analysis 的 process；应用地图优先 --app-map，其次 cases 的 \"app_map\"；启动 Activity 优先 --launch-activity，其次 cases 的 \"launch_activity\"（否则 monkey LAUNCHER）；若 case 含 \"test_account\" 则注入 Bench 测试账号到主线并提示执行 Agent",
    )
    p.add_argument(
        "--analysis",
        type=Path,
        default=None,
        help="Override analysis JSON path (default: outputs/<--case>.json)",
    )
    p.add_argument(
        "--cases",
        type=Path,
        default=ROOT / "configs" / "cases.json",
        help="Bench cases file (must contain --case when using --case)",
    )
    p.add_argument("--task", default=None, help="Main mission (required if no --case analysis)")
    p.add_argument(
        "--package",
        "-p",
        default=None,
        dest="target_package",
        help="Target app package（最高优先级）。不设且用 --case 时：先读 cases.json 的 package 字段，再用 outputs 里 process",
    )
    p.add_argument(
        "--launch-activity",
        default=None,
        metavar="CLASS_OR_COMPONENT",
        help='冷启动时优先 am start -n：完整类名如 com.pkg/.Main 或 com.pkg/com.pkg.Main；'
        '或与 package 拼成 component；也可用 pkg/cls。不设且用 --case 时读 cases.json 的 launch_activity；'
        '均未设则用 monkey LAUNCHER（与本仓库此前行为兼容）',
    )
    p.add_argument("--secrets", type=Path, default=ROOT / "configs" / "secrets.yaml")
    p.add_argument(
        "--llm-section",
        default=None,
        help="Model config section for text-only preflight/dependency reasoning (default: default_llm_section or llm)",
    )
    p.add_argument(
        "--vlm-section",
        default=None,
        help="Model config section for PhoneAgent VLM calls (default: default_vlm_section or qwen-vl-max)",
    )
    p.add_argument("--device", default=None, help="adb serial (`adb devices`); omit for default")
    p.add_argument(
        "--auto-install",
        action="store_true",
        help="If --case has apk_path and the target package is not installed, install the APK before execution.",
    )
    p.add_argument(
        "--reinstall",
        action="store_true",
        help="Install the case APK even if the target package is already installed.",
    )
    p.add_argument(
        "--app-map",
        type=Path,
        default=None,
        help="UI map JSON（AppMapLoader），优先级高于 cases.json 里该 case 的 app_map 字段",
    )
    p.add_argument("--max-steps", type=int, default=120)
    p.add_argument(
        "--max-minutes",
        type=float,
        default=None,
        metavar="MINUTES",
        help="Whole-run wall-clock time limit in minutes (stops at next step boundary); omit for no limit.",
    )
    p.add_argument(
        "--fuzz",
        action="store_true",
        help="After main task finishes, enter mutation/fuzz phase (same as fuzz_enabled)",
    )
    p.add_argument(
        "--fuzz-only",
        action="store_true",
        help="Skip main task phase; start directly in mutation mode",
    )
    p.add_argument(
        "--no-preflight",
        action="store_true",
        help="Skip empty-store planning phase (see executor/mission_preflight.py)",
    )
    p.add_argument(
        "--allow-soft-keyboard",
        action="store_true",
        help="Do not adb-set show_ime_with_hard_keyboard=0 before run",
    )
    p.add_argument(
        "--no-ui-semantic-map",
        action="store_true",
        dest="no_ui_semantic_map",
        help="不注入 uiautomator 无障碍树（纯截图+VLM）。环境变量 EXECUTOR_USE_UI_SEMANTIC_MAP=0 等价关闭",
    )
    p.add_argument(
        "--no-grid-screenshot",
        action="store_true",
        help="关闭默认坐标网格截图注入；默认开启，仅影响传给 VLM 的截图，不覆盖原始证据截图。",
    )
    p.add_argument(
        "--grid-step",
        type=int,
        default=100,
        help="坐标网格间距（像素）；默认 100。",
    )
    p.add_argument(
        "--no-adb-keyboard",
        action="store_true",
        help="禁用 ADB Keyboard：含 & / 非 ASCII 时只走 adb input text（易失败）。默认已启用；也可用 EXECUTOR_USE_ADB_KEYBOARD=0",
    )
    p.add_argument(
        "--adb-keyboard",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = p.parse_args()

    env_flag = os.environ.get("EXECUTOR_USE_UI_SEMANTIC_MAP")
    if env_flag is not None:
        use_ui_semantic_map = env_flag.strip().lower() in ("1", "true", "yes")
    else:
        use_ui_semantic_map = not args.no_ui_semantic_map

    env_adb_kb = os.environ.get("EXECUTOR_USE_ADB_KEYBOARD")
    use_adb_keyboard = True
    if env_adb_kb is not None:
        use_adb_keyboard = env_adb_kb.strip().lower() in ("1", "true", "yes")
    if args.no_adb_keyboard:
        use_adb_keyboard = False

    target_package = args.target_package
    task = args.task
    analysis: dict | None = None
    case_app_map_resolved: str | None = None
    case_launch_activity = ""
    case_repo_resolved: str | None = None
    case_apk_resolved: str | None = None
    test_account_mission_block = ""
    external_content_mission_block = ""
    condition_anchors: dict = {}

    if args.case:
        analysis_path = args.analysis
        if analysis_path is None:
            analysis_path = ROOT / "outputs" / f"{args.case}.json"
        analysis_path = analysis_path.resolve()
        if not analysis_path.is_file():
            print(
                f"❌ Analysis file not found: {analysis_path}\n"
                f"   Run: python3 run_case.py --case {args.case!r} -o {analysis_path}",
                file=sys.stderr,
            )
            sys.exit(3)
        cases_path = args.cases.resolve()
        if not cases_path.is_file():
            print(f"❌ cases.json not found: {cases_path}", file=sys.stderr)
            sys.exit(3)
        cases = load_cases_json(cases_path)
        if args.case not in cases:
            print(
                f"❌ Case {args.case!r} missing from {cases_path}",
                file=sys.stderr,
            )
            sys.exit(3)
        case_entry = cases[args.case]
        if not isinstance(case_entry, dict):
            print(
                f"❌ Case {args.case!r} 在 {cases_path} 中必须是 JSON 对象",
                file=sys.stderr,
            )
            sys.exit(3)
        test_account_mission_block = format_test_account_mission_block(case_entry)
        external_content_mission_block = format_external_content_fixtures_block(case_entry)
        path_vars = case_path_vars(cases)
        case_package = (case_entry.get("package") or "").strip()
        case_app_map_raw = (case_entry.get("app_map") or "").strip()
        case_launch_activity = (case_entry.get("launch_activity") or "").strip()
        case_repo_raw = (case_entry.get("repo_path") or "").strip()
        case_apk_raw = (case_entry.get("apk_path") or "").strip()
        if case_apk_raw:
            cap = resolve_case_path(
                case_apk_raw, path_vars=path_vars, relative_base=ROOT
            )
            if cap.is_file():
                case_apk_resolved = str(cap)
            else:
                print(
                    f"[!] cases.json 中 apk_path={case_apk_raw!r}（解析为 {cap}）不是有效文件；自动安装将不可用。",
                    file=sys.stderr,
                )
        if case_repo_raw:
            crp = resolve_case_path(
                case_repo_raw, path_vars=path_vars, relative_base=ROOT
            )
            if crp.is_dir():
                case_repo_resolved = str(crp)
                print(
                    f"[*] 主線熔斷依賴反思：将使用 repo_path → {case_repo_resolved!r}",
                    file=sys.stderr,
                )
            else:
                print(
                    f"[!] cases.json 中 repo_path={case_repo_raw!r}（解析为 {crp}）不是目录，已跳过检索。",
                    file=sys.stderr,
                )
        if case_app_map_raw:
            amp = resolve_case_path(
                case_app_map_raw, path_vars=path_vars, relative_base=ROOT
            )
            if amp.is_file():
                case_app_map_resolved = str(amp)
                print(
                    f"[*] 使用 configs/cases.json 中 {args.case!r} 的 app_map → {case_app_map_resolved!r}",
                    file=sys.stderr,
                )
            else:
                print(
                    f"[!] cases.json 中 {args.case!r} 的 app_map={case_app_map_raw!r} "
                    f"（解析为 {amp}）不是有效文件，已忽略。",
                    file=sys.stderr,
                )
        with open(analysis_path, "r", encoding="utf-8") as f:
            analysis = json.load(f)
        pkg = (analysis.get("process") or "").strip()
        heur = False
        if not pkg:
            pkg, heur = _infer_package_when_process_missing(analysis)
            if pkg and heur:
                print(
                    f"[!] 分析 JSON 的 process 为空，已从帧类名兜底推断为 {pkg!r}；若非真包请加 --package 或让 crash 内含 Process:",
                    file=sys.stderr,
                )
            elif pkg and not heur:
                print(
                    f"[!] process 为空，已从 parsed_summary 提取 Process: {pkg!r}",
                    file=sys.stderr,
                )
        # 包名优先级：--package > cases.json「package」> analysis「process」（及堆栈兜底）
        if not target_package and case_package:
            target_package = case_package
            print(
                f"[*] 使用 configs/cases.json 中为 {args.case!r} 配置的 package={target_package!r}",
                file=sys.stderr,
            )
        if not target_package:
            target_package = pkg
        if not task:
            task = _task_text_from_analysis_v2(analysis)
        condition_anchors = _condition_anchors_from_analysis(analysis)
        if not target_package:
            print(
                "❌ 无法确定目标应用包名：analysis JSON 中 `process` 为空/null，且无法用堆栈兜底，\n"
                "   且未传 --package，且 configs/cases.json 中该 case 未设置 \"package\"。\n"
                "   • 任选其一修复：在原 crash/log 中保留一行 `Process: com.xxx` 后再跑 run_case.py；\n"
                "   • 或在 outputs/*.json 里写上正确的 `\"process\": \"…\"`；\n"
                "   • 或在 configs/cases.json 对应 case 下增加 \"package\": \"com.example.app\"；\n"
                "   • 或：python3 run_executor.py --case YOUR_CASE --package com.example.app …",
                file=sys.stderr,
            )
            sys.exit(3)
    else:
        if not target_package or not task:
            p.error("Provide --case (with outputs/<case>.json), or both --package and --task")

    with open(args.secrets, "r", encoding="utf-8") as f:
        secrets = yaml.safe_load(f) or {}
    llm_section, llm_cfg = load_model_config(
        secrets,
        section=args.llm_section,
        default_section_key="default_llm_section",
        fallback_section="llm",
    )

    # --- Preflight: 默认「用户数据为空」下补足隐含前置（需 secrets 中 llm:） ---
    if (
        analysis is not None
        and not args.no_preflight
        and llm_cfg.get("api_key")
    ):
        try:
            from llm_client import LLMClient

            pll = LLMClient(str(args.secrets.resolve()), section=args.llm_section)
            print("[*] Preflight：在「默认空数据」假设下扩展主线任务 …")
            task, pf_meta = run_mission_preflight(
                task,
                analysis.get("llm") or {},
                llm_client=pll,
            )
            setup = pf_meta.get("setup_steps") or []
            if setup:
                print(f"[*] Preflight：规划了 {len(setup)} 条数据/环境准备步骤（先于复现）。概述：")
                for i, line in enumerate(setup[:12], start=1):
                    print(f"    ({i}) {line}")
                if len(setup) > 12:
                    print(f"    … 另有 {len(setup) - 12} 条")
            else:
                print("[*] Preflight：未发现额外 GUI 前置（或已由 combined_mission 内联）。")
            if pf_meta.get("notes"):
                print(f"[*] Preflight notes: {pf_meta['notes'][:500]}")
            if pf_meta.get("error"):
                print(f"[!] Preflight LLM 失败，已用语义兜底：{pf_meta['error']}", file=sys.stderr)
        except Exception as e:
            print(f"[!] Preflight 跳过（{e}），使用原始主线文案。", file=sys.stderr)
    elif analysis is not None and not args.no_preflight:
        print(
            "[!] Preflight 需要 secrets.yaml 中的 `llm:`（api_key）；当前跳过，可加 llm 或传 --no-preflight。",
            file=sys.stderr,
        )

    if test_account_mission_block:
        task = f"{task.rstrip()}\n\n{test_account_mission_block}"
        print(
            "[*] 已注入 configs/cases.json 中的 test_account（Bench 测试账号）到主线任务。",
            file=sys.stderr,
        )


    if external_content_mission_block:
        task = f"{task.rstrip()}\n\n{external_content_mission_block}"
        print(
            "[*] Injected configs/cases.json external_content_fixtures into the main mission.",
            file=sys.stderr,
        )

    supplemental_mission_block = "\n\n".join(
        block
        for block in (test_account_mission_block, external_content_mission_block)
        if block
    )

    vlm_section, _ = load_model_config(
        secrets,
        section=args.vlm_section,
        default_section_key="default_vlm_section",
        fallback_section="qwen-vl-max",
    )

    launch_activity_effective = (args.launch_activity or "").strip()
    if not launch_activity_effective and case_launch_activity:
        launch_activity_effective = case_launch_activity
        if args.case:
            print(
                f"[*] 使用 configs/cases.json 中 {args.case!r} 的 launch_activity={launch_activity_effective!r}",
                file=sys.stderr,
            )

    if args.app_map:
        app_map_path = str(args.app_map.resolve())
    else:
        app_map_path = case_app_map_resolved

    executor = Executor(
        task=task,
        mode="mission",
        fuzz_enabled=args.fuzz,
        device_id=args.device,
        secrets=secrets,
        max_steps=args.max_steps,
        max_minutes=args.max_minutes,
        fuzz_only=args.fuzz_only,
        target_package=target_package,
        app_map_path=app_map_path,
        plan_steps=None,
        suppress_soft_keyboard=not args.allow_soft_keyboard,
        use_ui_semantic_map=use_ui_semantic_map,
        use_adb_keyboard=use_adb_keyboard,
        launch_activity=launch_activity_effective or None,
        repo_root=case_repo_resolved,
        secrets_yaml_path=str(args.secrets.resolve()),
        test_account_mission_block=supplemental_mission_block,
        condition_anchors=condition_anchors,
        vlm_section=vlm_section,
        grid_screenshot=not args.no_grid_screenshot,
        grid_step=args.grid_step,
    )
    if args.auto_install or args.reinstall:
        if not case_apk_resolved:
            print(
                "❌ --auto-install/--reinstall 需要 configs/cases.json 中存在有效 apk_path。",
                file=sys.stderr,
            )
            sys.exit(3)
        if not target_package:
            print(
                "❌ --auto-install/--reinstall 需要先确定目标 package。",
                file=sys.stderr,
            )
            sys.exit(3)
        installed = executor.device.is_package_installed(target_package)
        if args.reinstall or not installed:
            reason = "强制重新安装" if args.reinstall else "设备未安装目标包"
            print(f"[*] {reason}，安装 APK：{case_apk_resolved}", file=sys.stderr)
            if not executor.device.install_apk(case_apk_resolved):
                print("❌ APK 安装失败，停止执行。", file=sys.stderr)
                sys.exit(4)
        else:
            print(
                f"[*] 目标包 {target_package!r} 已安装，跳过 APK 安装。",
                file=sys.stderr,
            )
    executor.run()


if __name__ == "__main__":
    main()
