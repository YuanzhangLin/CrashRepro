"""
执行前文本规划（preflight）：在默认「应用用户数据为空」下，补足隐含的数据/权限准备步骤。
使用 ``configs/secrets.yaml`` 的 ``llm:``（与 PhoneAgent 的 qwen-max 分离）。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional, Tuple


PREFLIGHT_SYSTEM = """你是一个 Android GUI 复现任务的「执行前规划」助手，输出交给自动化代理（可看截图、adb 点击）。
【硬假设】应用在设备上可供操作，但其**持久化用户内容视为空**：无历史条目、无已上传数据、无任何「以前创建」的业务对象，等价于清空数据后的首次可用状态（权限可能仍需首次授予）。
crash 分析报告里的前提、标题或现有复现表述，常会**隐含「已有某种数据」**（例如历史中已有「带图的日记」、「已导入卡组」）；在空数据前提下，这些是**不满足的**。

你要做的：
1. 逐项阅读「分析报告字段」里的前提与步骤，判断是否**依赖尚未存在的用户数据或可观察状态**。
2. 若依赖则写出**需在复现前完成的准备步骤**：通过应用内 GUI 能做到的具体操作（不写坐标），例如新建带图条目、导出前切换设置、导入文件等。**若某项只能手工推数据且无 UI 路径，在 notes 里说明无法仅靠自动化完成之处。**
3. 将「准备步骤」（若有）与「原先复现步骤」合并成一份**连续的 combined_mission**（简体中文，可用编号小节：一、环境与数据准备 … 二、崩溃复现 …），代理必须**先完成后段才做前段的逻辑顺序**要写清楚——准备永远在前。
4. 若完全不需要额外准备（例如仅从冷启动多点几下即可），setup_steps 用空数组，combined_mission 仍可简要重申空数据假设并重述复现路径。

务必只输出**一个合法 JSON 对象**（不要有 markdown 代码围栏），键：
{
  "assumption": "一句说明默认空数据的假设",
  "setup_steps": ["…", …],
  "repro_steps": ["来自输入的复现主干，可调顺序但勿删必要条件"],
  "notes": "对分析不确定点或无法用 GUI 实现的依赖的短评；无则可写 \"\"",
  "combined_mission": "整段可直接作为任务描述交给执行代理的长文本"
}
"""


def _parse_json_object(blob: str) -> Optional[Dict[str, Any]]:
    blob = blob.strip()
    blob = re.sub(r"^```(?:json)?\s*", "", blob)
    blob = re.sub(r"\s*```$", "", blob)
    try:
        out = json.loads(blob)
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", blob)
        if m:
            try:
                out = json.loads(m.group(0))
                return out if isinstance(out, dict) else None
            except json.JSONDecodeError:
                pass
        return None


def _fallback_combined(base_mission: str) -> Tuple[str, Dict[str, Any]]:
    preamble = (
        "【执行前规划 — 环境与数据假设】默认：本地用户业务数据为空（近似清空应用数据后初次使用），"
        "无历史条目、无离线文件，除非你先通过 GUI 自行创建。\n"
        "若后续复现步骤要求「已有的某类内容」（如带附件的条目、已完成同步的数据等），"
        "**你必须首先在应用内构造这些前置条件**，再执行原分析报告中的触发步骤。\n\n"
        "【由原分析整理的任务正文】\n"
    )
    meta = {"assumption": "用户数据默认为空（fallback）", "setup_steps": [], "source": "fallback"}
    return preamble + base_mission, meta


def run_mission_preflight(
    base_mission: str,
    llm_block: Optional[Dict[str, Any]],
    *,
    llm_client: Any,
) -> Tuple[str, Dict[str, Any]]:
    """
    调用正文 LLM 扩展任务；失败时返回带兜底前提的拼接文案。
    """
    llm_block = llm_block or {}
    user = {
        "base_mission_draft": base_mission,
        "analysis_preconditions": llm_block.get("preconditions") or [],
        "analysis_user_repro_steps": llm_block.get("user_repro_steps") or [],
        "analysis_uncertainties": llm_block.get("uncertainties") or [],
        "analysis_summary": (llm_block.get("summary") or "")[:2000],
        "instruction": "在满足「用户数据默认为空」下生成 JSON，键见系统说明。",
    }
    prompt = json.dumps(user, ensure_ascii=False, indent=2)

    try:
        raw = llm_client.call_chat(prompt, system_prompt=PREFLIGHT_SYSTEM, json_mode=True)
        parsed = _parse_json_object(raw)
        if not parsed:
            raise ValueError("preflight JSON parse failed")
        combined = (parsed.get("combined_mission") or "").strip()
        if not combined:
            merged = parsed.get("setup_steps") or []
            merged2 = parsed.get("repro_steps") or []
            parts = []
            if merged:
                parts.append("一、环境与数据准备\n" + "\n".join(f"({i}) {s}" for i, s in enumerate(merged, 1)))
            if merged2:
                parts.append("二、复现触发\n" + "\n".join(f"({i}) {s}" for i, s in enumerate(merged2, 1)))
            combined = "\n\n".join(parts) if parts else base_mission
        meta = {
            "assumption": parsed.get("assumption"),
            "setup_steps": parsed.get("setup_steps") or [],
            "repro_steps": parsed.get("repro_steps") or [],
            "notes": parsed.get("notes") or "",
            "source": "llm_preflight",
        }
        return combined, meta
    except Exception as e:
        fb, meta = _fallback_combined(base_mission)
        meta["error"] = str(e)
        return fb, meta
