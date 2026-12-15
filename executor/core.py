# executor/core.py
import time
import base64
import re
import hashlib
import traceback
import os
import json
import copy
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple
from PIL import Image, ImageDraw, ImageFont
from executor.memory import MemoryController
from executor.monitor import CrashMonitor
from executor.agent import PhoneAgent
from executor.device.android import AndroidDevice

# VLM 未挂载 uiautomator 树时占位（默认关闭语义地图时使用）
UI_SEMANTIC_MAP_DISABLED_PLACEHOLDER = """（本运行未注入 UI 语义地图 / uiautomator 无障碍树。
请仅凭「当前截图 + 任务 + 历史」推断界面；输出 Tap 时请给出与设备当前截图**同一像素坐标系**下可点击区域中心，勿引用不存在的 pos 行。）"""


def _condition_model_from_analysis(analysis_res: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "main_task_decomposition": analysis_res.get("main_task_decomposition") or [],
        "condition_factors": analysis_res.get("condition_factors") or [],
    }


def _merge_condition_model(
    prior: Optional[Dict[str, Any]],
    analysis_res: Dict[str, Any],
) -> Dict[str, Any]:
    """Keep factor identities stable across analyzer rounds."""
    incoming = _condition_model_from_analysis(analysis_res)
    if not prior:
        return incoming

    merged = copy.deepcopy(prior)
    if not merged.get("main_task_decomposition"):
        merged["main_task_decomposition"] = incoming.get("main_task_decomposition") or []

    existing = {
        str(f.get("factor_id")): copy.deepcopy(f)
        for f in (merged.get("condition_factors") or [])
        if f.get("factor_id")
    }
    order = [
        str(f.get("factor_id"))
        for f in (merged.get("condition_factors") or [])
        if f.get("factor_id")
    ]
    immutable_keys = {
        "factor_id",
        "type",
        "derived_from_steps",
        "original_value",
        "source",
        "is_core_to_crash",
    }
    mutable_keys = {
        "current_value",
        "candidate_mutations",
        "coverage_status",
        "why_relevant",
    }

    for inc in incoming.get("condition_factors") or []:
        fid = str(inc.get("factor_id") or "").strip()
        if not fid:
            continue
        if fid not in existing:
            existing[fid] = copy.deepcopy(inc)
            order.append(fid)
            continue
        base = existing[fid]
        for key in mutable_keys:
            value = inc.get(key)
            if value in (None, "", []):
                continue
            if key == "candidate_mutations":
                old = base.get(key) or []
                combined = []
                for item in [*old, *value]:
                    if item not in combined:
                        combined.append(item)
                base[key] = combined
            else:
                base[key] = value
        for key in immutable_keys:
            if key not in base and inc.get(key) not in (None, "", []):
                base[key] = inc.get(key)

    merged["condition_factors"] = [existing[fid] for fid in order if fid in existing]
    return merged


def _apply_condition_model_updates(
    model: Optional[Dict[str, Any]],
    updates: Any,
) -> Dict[str, Any]:
    model = copy.deepcopy(model or {
        "main_task_decomposition": [],
        "condition_factors": [],
    })
    if not isinstance(updates, list):
        return model
    factors = model.setdefault("condition_factors", [])
    by_id = {
        str(f.get("factor_id")): f
        for f in factors
        if isinstance(f, dict) and f.get("factor_id")
    }
    for upd in updates:
        if not isinstance(upd, dict):
            continue
        action = str(upd.get("action") or "").strip()
        fid = str(upd.get("factor_id") or "").strip()
        if action == "add_factor":
            factor = upd.get("factor")
            if isinstance(factor, dict) and factor.get("factor_id") and str(factor.get("factor_id")) not in by_id:
                factors.append(factor)
                by_id[str(factor.get("factor_id"))] = factor
            continue
        if not fid or fid not in by_id:
            continue
        factor = by_id[fid]
        value = upd.get("value")
        if action == "add_candidate_mutation" and value not in (None, ""):
            vals = factor.setdefault("candidate_mutations", [])
            if value not in vals:
                vals.append(value)
        elif action == "set_coverage" and value not in (None, ""):
            factor["coverage_status"] = value
        elif action == "update_factor_note":
            reason = upd.get("reason")
            if reason:
                factor["why_relevant"] = reason
    return model


def _compact_mutation_meta(meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    meta = meta or {}
    keys = [
        "id",
        "mutation_rule",
        "mutation_type",
        "mutation_selection",
        "factor_definitions",
        "mutated_factors",
        "preserved_factors",
        "original_value",
        "current_value",
        "mutated_value",
        "mutation_basis",
        "evidence_used",
        "target_activity",
        "condition_model_ref",
        "mutation_key",
    ]
    return {k: meta.get(k) for k in keys if meta.get(k) not in (None, "", [])}


def _factor_definitions_for_meta(
    factors: Optional[List[Dict[str, Any]]],
    meta: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    meta = meta or {}
    ids: List[str] = []
    for key in ("mutated_factors", "preserved_factors"):
        vals = meta.get(key) or []
        if isinstance(vals, str):
            vals = [vals]
        for value in vals:
            s = str(value).strip()
            if s and s not in ids:
                ids.append(s)
    by_id = {
        str(f.get("factor_id")): f
        for f in (factors or [])
        if isinstance(f, dict) and f.get("factor_id")
    }
    out = []
    for fid in ids:
        f = by_id.get(fid)
        if not f:
            continue
        out.append(
            {
                "factor_id": fid,
                "type": f.get("type"),
                "constructibility": f.get("constructibility"),
                "original_value": f.get("original_value"),
                "current_value": f.get("current_value"),
                "coverage_status": f.get("coverage_status"),
                "why_relevant": f.get("why_relevant"),
            }
        )
    return out


def _factor_constructibility(
    factors: Optional[List[Dict[str, Any]]],
    factor_ids: Any,
) -> str:
    if isinstance(factor_ids, str):
        factor_ids = [factor_ids]
    ids = {str(x).strip() for x in (factor_ids or []) if str(x).strip()}
    for f in factors or []:
        if str(f.get("factor_id")) in ids:
            c = str(f.get("constructibility") or "").strip()
            if c:
                return c
    return "unknown"


def _mutation_priority(item: Dict[str, Any], factors: Optional[List[Dict[str, Any]]]) -> int:
    constructibility = _factor_constructibility(factors, item.get("mutated_factors"))
    mtype = str(item.get("mutation_type") or "").strip()
    if mtype == "negative_control":
        return 9
    if mtype in ("positive_contrast", "target_object_scope", "data_attribute"):
        base = 0
    elif mtype in ("collection_state", "operation_primitive", "gui_gesture", "page_context"):
        base = 2
    elif mtype == "sequence_state":
        base = 5
    elif mtype == "internal_state":
        base = 7
    else:
        base = 3
    if constructibility == "gui_direct":
        return base
    if constructibility == "gui_indirect":
        return base + 1
    if constructibility == "unknown" and mtype != "internal_state":
        return base + 2
    if constructibility == "internal_only" or mtype == "internal_state":
        return max(base, 7)
    return base + 3


def _action_string_is_swipe(action: Optional[str]) -> bool:
    """判斷 VLM 輸出的 action 字串是否為滑動（用於重複熔斷閾值分流）。"""
    if not action:
        return False
    return "Swipe" in action


# 連續重複同一 action 時：same_action_count 熔斷閾值（本步執行後若 count 達到則觸發）
# 非滑動：>=2 約為「第 3 次起算重複」後熔斷；滑動：>=9 為連續 10 次完全相同滑動後熔斷（避免列表探索過早打斷）
DUP_FUSE_THRESHOLD_NON_SWIPE = 2
DUP_FUSE_THRESHOLD_SWIPE = 9


_UI_DELTA_LINE_RE = re.compile(
    r"^(?P<prefix>\s*-\s*)(?P<label>.+?):\s*\[(?P<state>clickable|static)\]\s*"
    r"pos=\[(?P<x>\d+)\s*,\s*(?P<y>\d+)\]\s*size=\[(?P<w>\d+)x(?P<h>\d+)\]",
    re.MULTILINE,
)


def _normalize_ui_label(label: str) -> str:
    return re.sub(r"\s+", " ", (label or "").strip()).lower()


def _extract_last_tap_coord(action: Optional[str]) -> Optional[Tuple[int, int]]:
    if not action:
        return None
    m = re.search(r"Tap.*?element=\[\s*(\d+)\s*,\s*(\d+)\s*\]", action)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _parse_ui_delta_elements(ui_context: str) -> List[Dict[str, Any]]:
    elements: List[Dict[str, Any]] = []
    for idx, m in enumerate(_UI_DELTA_LINE_RE.finditer(ui_context or "")):
        label = (m.group("label") or "").strip()
        state = m.group("state")
        x, y = int(m.group("x")), int(m.group("y"))
        w, h = int(m.group("w")), int(m.group("h"))
        elements.append(
            {
                "index": idx,
                "line": m.group(0),
                "span": m.span(0),
                "label": label,
                "label_norm": _normalize_ui_label(label),
                "state": state,
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "identity": (_normalize_ui_label(label), state, x, y),
                "pos_key": (_normalize_ui_label(label), x, y),
            }
        )
    return elements


def _annotate_ui_context_delta(
    previous_ui_context: str,
    current_ui_context: str,
    last_action: Optional[str],
    *,
    ratio_threshold: float = 0.35,
    max_marked_lines: int = 12,
) -> str:
    """Append generic UI semantic delta hints to the current UI map.

    The delta is intentionally case-agnostic: it only compares the previous and
    current accessibility maps, then highlights small/local changes likely
    caused by the previous action, such as menus, dialogs, search results, or
    focus-state changes.
    """
    if not previous_ui_context or not current_ui_context:
        return current_ui_context
    if current_ui_context.strip().startswith(UI_SEMANTIC_MAP_DISABLED_PLACEHOLDER[:12]):
        return current_ui_context

    prev = _parse_ui_delta_elements(previous_ui_context)
    curr = _parse_ui_delta_elements(current_ui_context)
    if not prev or not curr:
        return current_ui_context

    prev_ids = {e["identity"] for e in prev}
    prev_pos_keys = {e["pos_key"]: e for e in prev}
    curr_ids = {e["identity"] for e in curr}

    new_items = [e for e in curr if e["identity"] not in prev_ids]
    removed_count = len([e for e in prev if e["identity"] not in curr_ids])
    changed_items = [
        e
        for e in curr
        if e["identity"] in prev_ids
        and e["pos_key"] in prev_pos_keys
        and (
            e["state"] != prev_pos_keys[e["pos_key"]]["state"]
            or e["w"] != prev_pos_keys[e["pos_key"]]["w"]
            or e["h"] != prev_pos_keys[e["pos_key"]]["h"]
        )
    ]

    changed_total = len(new_items) + len(changed_items) + removed_count
    if changed_total == 0:
        return current_ui_context

    ratio = changed_total / max(len(curr), 1)
    # If the whole page changed, this is likely navigation rather than a local
    # action-induced overlay. Avoid over-annotating large transitions.
    if ratio > ratio_threshold and len(new_items) > max_marked_lines:
        return current_ui_context

    marked: Dict[int, str] = {}
    for e in new_items[:max_marked_lines]:
        marked[e["index"]] = " [NEW_AFTER_LAST_ACTION]"
    remaining = max_marked_lines - len(marked)
    if remaining > 0:
        for e in changed_items[:remaining]:
            marked.setdefault(e["index"], " [CHANGED_AFTER_LAST_ACTION]")

    if not marked:
        return current_ui_context

    pieces: List[str] = []
    last_end = 0
    for e in curr:
        start, end = e["span"]
        pieces.append(current_ui_context[last_end:end])
        if e["index"] in marked:
            pieces.append(marked[e["index"]])
        last_end = end
    pieces.append(current_ui_context[last_end:])
    annotated = "".join(pieces)

    last_tap = _extract_last_tap_coord(last_action)
    near_last_tap = []
    if last_tap:
        lx, ly = last_tap
        near_last_tap = [
            e
            for e in new_items
            if abs(e["x"] - lx) <= 180 and abs(e["y"] - ly) <= 260
        ][:5]

    summary_lines = [
        "",
        "",
        "【UI 变化摘要 / UI Semantic Delta】",
        f"- 上一步动作: {last_action or '无'}",
        f"- 当前元素数: {len(curr)}；新增: {len(new_items)}；变化: {len(changed_items)}；消失: {removed_count}；变化比例: {ratio:.1%}",
        "- 若上一动作意图是展开菜单、打开弹窗、进入编辑态、显示候选项或触发动态 UI，请优先检查带 [NEW_AFTER_LAST_ACTION] 或 [CHANGED_AFTER_LAST_ACTION] 的元素。",
        "- 除非任务明确要求关闭/折叠，否则不要机械重复点击与上一步相同的坐标；相同 label 有多个候选时，优先选择上一步后新出现的候选。",
    ]
    if near_last_tap:
        summary_lines.append("- 靠近上一步点击位置的新元素候选：")
        for e in near_last_tap:
            summary_lines.append(
                f"  * {e['label']}: [{e['state']}] pos=[{e['x']},{e['y']}] size=[{e['w']}x{e['h']}]"
            )

    return annotated + "\n".join(summary_lines)


class AppMapLoader:
    def __init__(self, map_path: str):
        self.map_path = map_path
        self.units = []
        self.jump_graph = {}
        self.entry_points = []
        self._load()
    
    def _load(self):
        if not os.path.exists(self.map_path):
            print(f"[!] 应用地图文件不存在：{self.map_path}")
            return
        
        try:
            with open(self.map_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            self.units = data.get('units') or data.get('topology') or []
            
            for unit in self.units:
                unit_id = unit.get('unit_id')
                self.jump_graph[unit_id] = []
                
                if unit.get('is_entry_point'):
                    self.entry_points.append(unit_id)
                
                for el in unit.get('ui_elements', []):
                    target = (el.get('interaction') or {}).get('target_unit')
                    if target:
                        self.jump_graph[unit_id].append({
                            'element_id': el.get('id'),
                            'element_text': el.get('text'),
                            'target': target
                        })
            
            print(f"[✅] 应用地图已加载：{len(self.units)} 个组件")
        except Exception as e:
            print(f"[!] 加载应用地图失败：{e}")
    
    def get_unit_info(self, unit_id: str) -> dict:
        for unit in self.units:
            if unit.get('unit_id') == unit_id:
                return unit
        return {}
    
    def get_jump_targets(self, unit_id: str) -> list:
        return self.jump_graph.get(unit_id, [])
    
    def find_element_for_target(self, current_unit: str, target_unit: str) -> dict:
        for jump in self.jump_graph.get(current_unit, []):
            if jump['target'] == target_unit:
                return jump
        return {}
    
    def get_all_units(self) -> list:
        return self.units
    
    def get_entry_points(self) -> list:
        return self.entry_points
    
    def to_prompt_context(self, current_unit: str = None, global_overview: bool = False) -> str:
        if not self.units:
            return "【应用地图】: 未加载任何组件\n"
        
        context = "=" * 60 + "\n"
        context += "📱 AIST 应用组件交互语义与跳转地图\n"
        context += "=" * 60 + "\n\n"
        
        for unit in self.units:
            unit_id = unit.get('unit_id')
            unit_type = unit.get('unit_type', 'Activity')
            is_entry = unit.get('is_entry_point', False)
            entry_tag = " 🌟 [APP 入口点]" if is_entry else ""
            
            context += f"【组件】: {unit_id} ({unit_type}){entry_tag}\n"
            
            if unit.get('layout'):
                context += f"   XML 布局：{unit.get('layout')}\n"
            
            destinations = set()
            elements = unit.get('ui_elements', [])
            for el in elements:
                target = (el.get('interaction') or {}).get('target_unit')
                if target:
                    destinations.add(target)
            
            if destinations:
                activity_destinations = [d for d in destinations if '(' not in d]
                if activity_destinations:
                    context += f"   🚩 可跳转至：{' ➔ '.join(sorted(activity_destinations))}\n"
                else:
                    context += f"   📍 终点页 (无出站跳转)\n"
            else:
                context += f"   📍 终点页 (无出站跳转)\n"
            
            layout_els = [e for e in elements if e.get('location') == 'layout']
            menu_els = [e for e in elements if e.get('location') == 'menu']
            other_els = [e for e in elements if e.get('location') not in ['layout', 'menu']]
            
            def _draw_section(title, el_list):
                if not el_list:
                    return ""
                section = f"\n  --- {title} ---\n"
                for el in el_list:
                    logic = el.get('business_logic')
                    inter = el.get('interaction') or {}
                    target = inter.get('target_unit')
                    
                    if not logic and not target:
                        symbol = "⚪"
                    elif target:
                        symbol = "🔗"
                    else:
                        symbol = "⚡"
                    
                    el_id = el.get('id', 'unknown')
                    el_text = el.get('text', '')
                    
                    section += f"  {symbol} [{el_id}]"
                    if el_text:
                        section += f"\n     文本：\"{el_text}\""
                    if logic:
                        section += f"\n     功能：{logic}"
                    if target and '(' not in target:
                        section += f"\n     动作：跳转至 {target}"
                    section += "\n"
                
                return section
            
            context += _draw_section("页面布局 (Layout)", layout_els)
            context += _draw_section("系统菜单 (Menu)", menu_els)
            if other_els:
                context += _draw_section("动态/代码元素", other_els)
            
            context += "\n" + "-" * 40 + "\n\n"
        
        context += "=" * 60 + "\n"
        context += "全量语义地图结束\n"
        context += "=" * 60 + "\n"
        
        return context
    
    def infer_unit_from_activity(self, activity: str) -> str:
        if not activity or activity == "UnknownActivity":
            return ""
        
        for unit in self.units:
            unit_id = unit.get('unit_id', '')
            if unit_id in activity or activity.split('.')[-1] in unit_id:
                return unit_id
        
        activity_short = activity.split('/')[-1].split('.')[-1] if '/' in activity else activity.split('.')[-1]
        for unit in self.units:
            if activity_short in unit.get('unit_id', ''):
                return unit.get('unit_id')
        
        return ""


class Executor:
    def __init__(self, task: str, mode: str, fuzz_enabled: bool, 
             device_id: Optional[str], secrets: Dict[str, Any], max_steps: int,
             fuzz_only: bool = False, target_package: str = None,
             app_map_path: str = None,
             plan_steps: Optional[List[Dict[str, Any]]] = None,
             suppress_soft_keyboard: bool = True,
             use_ui_semantic_map: bool = True,
             use_adb_keyboard: bool = True,
             launch_activity: Optional[str] = None,
             repo_root: Optional[str] = None,
             secrets_yaml_path: Optional[str] = None,
             test_account_mission_block: str = "",
             condition_anchors: Optional[Dict[str, Any]] = None,
             vlm_section: Optional[str] = None,
             grid_screenshot: bool = True,
             grid_step: int = 100,
             max_minutes: Optional[float] = None):
        self.main_task = task
        self.test_account_mission_block = (test_account_mission_block or "").strip()
        self.condition_anchors = condition_anchors or {}
        self.mode = mode
        self.fuzz_enabled = fuzz_enabled
        self.max_steps = max_steps
        self.max_minutes = float(max_minutes) if max_minutes and max_minutes > 0 else None
        self.run_started_at: Optional[float] = None
        self.target_package = target_package
        self.launch_activity = (launch_activity or "").strip() or None
        self.app_map_path = app_map_path
        self.suppress_soft_keyboard = suppress_soft_keyboard
        self.use_ui_semantic_map = use_ui_semantic_map
        self.grid_screenshot = bool(grid_screenshot)
        self.grid_step = max(20, int(grid_step or 100))
        
        self.device = AndroidDevice(device_id=device_id, use_adb_keyboard=use_adb_keyboard)
        self.device.target_package = target_package
        self.agent = PhoneAgent(secrets=secrets, model_section=vlm_section)
        
        self.app_map = None
        if app_map_path and os.path.exists(app_map_path):
            self.app_map = AppMapLoader(app_map_path)
        
        self.run_id = f"run_{int(time.time())}"
        self.screenshot_dir = os.path.join("runs", self.run_id, "screenshots")
        os.makedirs(self.screenshot_dir, exist_ok=True)
        print(f"[*] 截圖將保存至：{self.screenshot_dir}")
        
        self.interaction_log_path = os.path.join(self.screenshot_dir, "../interaction.log")
        run_dir = os.path.dirname(os.path.abspath(self.interaction_log_path))
        self.task_segments_path = os.path.join(run_dir, "task_segments.json")
        self.task_segments_log_path = os.path.join(run_dir, "task_segments.log")
        self.task_missions_log_path = os.path.join(run_dir, "task_missions.log")
        self.condition_model_path = os.path.join(run_dir, "condition_model.json")
        self.mutation_attempts_path = os.path.join(run_dir, "mutation_attempts.json")
        self.usage_summary_path = os.path.join(run_dir, "usage_summary.json")
        self._task_segments_closed: List[Dict[str, Any]] = []
        self._segment_counter = 0
        self._current_segment: Optional[Dict[str, Any]] = None
        self._segment_active_key: Optional[Tuple[Any, ...]] = None
        self.step_count = 0
        self._last_analyzer_log_info = {}
        self._init_interaction_log()
        self._init_task_segment_logs()
        
        self.memory = MemoryController(screenshot_dir=self.screenshot_dir)
        self.monitor = CrashMonitor(device_id=device_id, callback=self.on_crash_detected, 
                                    log_dir=os.path.join(self.screenshot_dir, "../crash_logs"), target_package=target_package)
        
        self.is_running = True
        self.consecutive_package_switch = 0
        self.current_unit = ""
        
        self.last_action = None
        self.same_action_count = 0
        self._previous_ui_context_for_delta = ""
        self.plan_steps = plan_steps or []
        self.plan_step_index = 0
        
        if fuzz_only:
            self.current_phase = "mutation"
            self.current_sub_task = None
            print("[*] 🚀 直接進入 Fuzz 模式，由 Analyzer 生成子任務")
        else:
            self.current_phase = "task"
            self.current_sub_task = task
            print(f"[*] 🚀 執行主線任務，完成後{'進入 Fuzz' if fuzz_enabled else '結束'}")

        if self.plan_steps:
            # Plan-driven mode: treat plan steps as the authoritative sequence.
            self.current_phase = "mutation"
            self.current_sub_task = None
            print(f"[*] 📋 已載入外部 Plan，共 {len(self.plan_steps)} 步，將按 Plan 推進執行")
        
        self.last_page_hash = None
        self.stuck_count = 0
        self._cleanup_done = False
        
        if self.target_package:
            print(f"[*] 📱 目标应用包名：{self.target_package}（将于 run() 开始时 force-stop 并冷启动）")
            if self.launch_activity:
                print(f"[*] 冷启动优先 Activity：{self.launch_activity!r}（am start -n；失败则 monkey）")
        self.global_plan_data = {} 
        self.global_plan_str = ""
        self.repo_root = (repo_root or "").strip() or None
        self.secrets_yaml_path = (secrets_yaml_path or "").strip() or None
        self.dependency_retry_consumed = False
        if self.use_ui_semantic_map:
            print("[*] UI 语义地图：开启（每步 adb uiautomator dump → 注入 VLM）；传 --no-ui-semantic-map 或 EXECUTOR_USE_UI_SEMANTIC_MAP=0 可关闭")
        else:
            print("[*] UI 语义地图：关闭（纯视觉；移除 --no-ui-semantic-map 或设 EXECUTOR_USE_UI_SEMANTIC_MAP=1 可恢复）")
        if self.grid_screenshot:
            print(f"[*] 坐标网格截图：默认开启（step={self.grid_step}px，仅注入 VLM，原始证据截图不覆盖）")

    def _restart_target_app_for_clean_start(self) -> None:
        """每次执行 run 前重启目标包：优先启动配置的 Activity，否则走 LAUNCHER/monkey。"""
        if not self.target_package:
            return
        print("[*] 执行前重启目标应用（force-stop → 从桌面入口启动）…")
        try:
            self.device.force_stop(self.target_package)
            time.sleep(1)
            self.device.launch_app(self.target_package, self.launch_activity)
        except Exception as e:
            print(f"[!] 执行前重启失败：{e}")

    def _init_interaction_log(self):
        try:
            with open(self.interaction_log_path, 'w', encoding='utf-8') as f:
                f.write("=" * 80 + "\n")
                f.write("📝 Android 自动化测试交互日志\n")
                f.write("=" * 80 + "\n")
                f.write(f"开始时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write(f"主线任务：{self.main_task}\n")
                f.write(f"目标应用：{self.target_package or '未指定'}\n")
                f.write(f"应用地图：{self.app_map_path or '未加载'}\n")
                if self.max_minutes:
                    f.write(f"时长上限：{self.max_minutes:g} 分钟\n")
                f.write("每步明细见下方 [STEP nnnn] 块（与本 run 目录下 final_execution JSON 对应）。\n")
                f.write(
                    "任務索引：同目录 task_segments.json / task_segments.log；"
                    "主任务与变异任务摘要见 task_missions.log。\n"
                )
                f.write("=" * 80 + "\n\n")
            print(f"[*] 交互日志（逐步追加）：{self.interaction_log_path}")
        except Exception as e:
            print(f"[!] 初始化交互日志失败：{e}")

    def _make_grid_screenshot(self, src_path: str, step: int) -> str:
        if not self.grid_screenshot:
            return src_path
        try:
            src = Path(src_path)
            grid_path = src.with_name(f"{src.stem}_grid{src.suffix}")
            with Image.open(src_path) as im:
                img = im.convert("RGBA")
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            w, h = img.size
            font = ImageFont.load_default()
            minor = max(1, step // 2)

            for x in range(0, w, minor):
                is_major = x % step == 0
                color = (255, 60, 60, 150) if is_major else (255, 60, 60, 55)
                draw.line([(x, 0), (x, h)], fill=color, width=2 if is_major else 1)
            for y in range(0, h, minor):
                is_major = y % step == 0
                color = (60, 120, 255, 150) if is_major else (60, 120, 255, 55)
                draw.line([(0, y), (w, y)], fill=color, width=2 if is_major else 1)

            for x in range(0, w, step):
                label = str(x)
                draw.rectangle((x + 2, 2, x + 2 + len(label) * 7 + 4, 15), fill=(0, 0, 0, 120))
                draw.text((x + 4, 4), label, fill=(255, 255, 255, 230), font=font)
            for y in range(0, h, step):
                label = str(y)
                draw.rectangle((2, y + 2, 2 + len(label) * 7 + 4, y + 15), fill=(0, 0, 0, 120))
                draw.text((4, y + 4), label, fill=(255, 255, 255, 230), font=font)

            Image.alpha_composite(img, overlay).convert("RGB").save(grid_path)
            return str(grid_path)
        except Exception as e:
            print(f"[!] 生成坐标网格截图失败，回退原图：{e}")
            return src_path

    def _infer_current_unit(self, activity: str) -> str:
        if not self.app_map:
            return ""
        
        unit_id = self.app_map.infer_unit_from_activity(activity)
        if unit_id:
            self.current_unit = unit_id
        return unit_id

    def _append_step_interaction_log(
        self,
        step: int,
        *,
        phase: str,
        activity: str,
        current_unit: str,
        sub_task: str,
        screenshot_path: str,
        res: Optional[Dict[str, Any]],
        adb_result: str,
        analyzer_note: Optional[Dict[str, Any]] = None,
    ) -> None:
        """將本宏步（截圖 → 可選 Analyzer → Execute）寫入 interaction.log。"""
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        thinking = ""
        action_txt = ""
        finished = ""
        if res:
            thinking = str(res.get("thinking", "") or "").replace("\n", " ").strip()
            action_txt = str(res.get("action", "") or "").strip()
            finished = repr(res.get("finished"))

        def _truncate(s: str, n: int) -> str:
            s = (s or "").strip()
            return s if len(s) <= n else s[: n - 3] + "..."

        lines = [
            "",
            "=" * 80,
            f"[STEP {step:04d}] {ts}",
            f"phase={phase} | activity={activity} | ui_map_unit={current_unit or '-'}",
            f"screenshot={screenshot_path}",
            _truncate(f"sub_task={sub_task}", 2000),
        ]
        if analyzer_note is not None:
            try:
                lines.append("[analyzer]")
                lines.append(json.dumps(analyzer_note, indent=2, ensure_ascii=False)[:8000])
            except TypeError:
                lines.append(str(analyzer_note))
        lines.extend(
            [
                "[execute_vlm]",
                _truncate(f"thinking={thinking}", 2400),
                f"action={action_txt}",
                f"finished={finished}",
                f"adb={adb_result}",
            ]
        )
        if res:
            try:
                raw = json.dumps(res, ensure_ascii=False, indent=2)
                cap = 12000
                if len(raw) > cap:
                    raw = raw[:cap] + "\n... [truncated]"
                lines.append("[vlm_json]")
                lines.append(raw)
            except (TypeError, ValueError):
                lines.append(f"[vlm_json] {res!r}")
        lines.append("=" * 80)

        try:
            with open(self.interaction_log_path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
                f.flush()
        except Exception as e:
            print(f"[!] 追加交互日志失败：{e}")

    def _append_fuse_reflection_log(
        self,
        *,
        executor_step: int,
        fuse_rule_reason: str,
        screenshot_path: str,
        diagnosis: Optional[Dict[str, Any]],
    ) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            "",
            "*" * 40,
            f"[FUSE_REFLECT] {ts} executor_step={executor_step}",
            f"fuse_rule_reason={fuse_rule_reason}",
            f"screenshot={screenshot_path}",
        ]
        if diagnosis is None:
            lines.append("diagnosis=(skipped or disabled)")
        else:
            try:
                lines.append(json.dumps(diagnosis, ensure_ascii=False, indent=2)[:12000])
            except (TypeError, ValueError):
                lines.append(repr(diagnosis))
        lines.append("*" * 40)
        try:
            with open(self.interaction_log_path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
                f.flush()
        except Exception as e:
            print(f"[!] 追加熔斷反思日誌失败：{e}")

    def _append_dependency_retry_log(
        self,
        payload: Dict[str, Any],
        *,
        retrieval_excerpt: Optional[str] = None,
    ) -> None:
        """Writes JSON summary + optional long retrieval excerpt block (not embedded in JSON)."""
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        excerpt = (retrieval_excerpt or "").strip() or None
        if excerpt is None:
            excerpt = (payload.pop("retrieval_excerpt", None) or "").strip() or None

        lines = [
            "",
            "*" * 40,
            f"[DEPENDENCY_RETRY] {ts}",
        ]
        try:
            lines.append(json.dumps(payload, ensure_ascii=False, indent=2)[:28000])
        except (TypeError, ValueError):
            lines.append(repr(payload))
        if excerpt:
            cap = 22000
            lines.append("")
            lines.append(
                "--- dependency_retry: code retrieval excerpt（已送入改寫主任務 LLM；與下方 JSON 中 retrieval_summary 對照）---"
            )
            if len(excerpt) > cap:
                lines.append(
                    excerpt[:cap]
                    + f"\n…（以下省略，摘录总长约 {len(excerpt)} 字符）"
                )
            else:
                lines.append(excerpt)
        lines.append("*" * 40)
        try:
            with open(self.interaction_log_path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
                f.flush()
        except Exception as e:
            print(f"[!] 追加依賴反思日誌失败：{e}")

    def _try_dependency_mission_revision(
        self,
        *,
        fuse_diagnosis: Optional[Dict[str, Any]],
        fuse_rule_reason: str,
    ) -> bool:
        """
        若熔斷診斷齊全且尚未消耗重試額度，走 LLM 門控 + 可選檢索 + 改寫主任務；
        成功時只重置任務/規劃並返回 True，保留當前 UI 狀態繼續執行。
        """
        if self.dependency_retry_consumed:
            return False
        if not fuse_diagnosis or fuse_diagnosis.get("diagnose_error"):
            return False
        if not self.secrets_yaml_path or not Path(self.secrets_yaml_path).is_file():
            return False

        from executor.dependency_retry import try_revise_main_mission_after_fuse

        repo = Path(self.repo_root) if self.repo_root else None
        try:
            result = try_revise_main_mission_after_fuse(
                fuse_diagnosis=fuse_diagnosis,
                main_task=self.main_task,
                repo_root=repo if (repo and repo.is_dir()) else None,
                secrets_yaml_path=self.secrets_yaml_path,
            )
        except Exception as e:
            print(f"[!] 依賴反思管線異常：{e}")
            self._append_dependency_retry_log(
                {"fuse_rule": fuse_rule_reason, "error": str(e)}
            )
            return False

        if not result:
            self._append_dependency_retry_log(
                {"fuse_rule": fuse_rule_reason, "note": "no_llm_or_init_failed"}
            )
            return False

        revised = (result.get("revised_mission") or "").strip()
        if not revised:
            self._append_dependency_retry_log({"fuse_rule": fuse_rule_reason, **result})
            return False

        self.main_task = revised
        self.dependency_retry_consumed = True
        try:
            with open(self.interaction_log_path, "a", encoding="utf-8") as f:
                f.write(f"\n[主线任务已更新 — dependency retry]\n{self.main_task}\n")
                f.flush()
        except Exception:
            pass

        if self.app_map:
            map_global_view = self.app_map.to_prompt_context(global_overview=True)
        else:
            map_global_view = (
                "【應用地圖】：未提供。請僅根據原始任務拆解為 2～4 個高層步驟，"
                "業務描述、不涉及具體座標或 resource-id；若有權限彈窗或首次啟動等前置，寫入 pre_conditions。"
            )
        self.global_plan_data = self.agent.predict_plan(self.main_task, map_global_view)
        self.global_plan_str = json.dumps(
            self.global_plan_data, indent=2, ensure_ascii=False
        )
        print("\n" + "=" * 20 + " [DEPENDENCY RETRY — 新任務 + Planning] " + "=" * 20)
        print(self.global_plan_str)
        print("=" * 76)

        self._append_dependency_retry_log(
            {
                "fuse_rule": fuse_rule_reason,
                "revised_mission": revised,
                "user_steps_summary": result.get("user_steps_summary"),
                "gate_rationale": result.get("rationale"),
                "dependency_gate_eligible": True,
                "retrieval_summary": result.get("retrieval_summary"),
            },
            retrieval_excerpt=str(result.get("retrieval_excerpt") or ""),
        )
        return True

    def _init_task_segment_logs(self) -> None:
        """任務分段索引：主線 / 變子任務對應宏步 step 區間。"""
        try:
            with open(self.task_segments_log_path, "w", encoding="utf-8") as f:
                f.write("=" * 72 + "\n")
                f.write("任務分段索引（task segments）\n")
                f.write(f"run_id={self.run_id}\n")
                f.write(f"開始時間：{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("格式：step_start–step_end | phase | 序列位置 | 目標摘要\n")
                f.write("=" * 72 + "\n\n")
            with open(self.task_missions_log_path, "w", encoding="utf-8") as f:
                f.write("=" * 72 + "\n")
                f.write("任务与变异任务摘要（task missions）\n")
                f.write(f"run_id={self.run_id}\n")
                f.write(f"开始时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write(f"目标应用：{self.target_package or '未指定'}\n")
                f.write(f"应用地图：{self.app_map_path or '未加载'}\n")
                if self.condition_anchors:
                    f.write("[CONDITION_ANCHORS]\n")
                    f.write(json.dumps(self.condition_anchors, ensure_ascii=False, indent=2) + "\n")
                f.write("=" * 72 + "\n\n")
                f.write("[MAIN_TASK]\n")
                f.write((self.main_task or "").strip() + "\n\n")
            self._write_task_segments_json()
            print(f"[*] 任務分段日誌：{self.task_segments_log_path}")
            print(f"[*] 任務摘要日誌：{self.task_missions_log_path}")
        except Exception as e:
            print(f"[!] 初始化 task_segments 日誌失敗：{e}")

    def _segment_identity(
        self,
        phase: str,
        seq_index: int,
        sub_task: str,
        mutation_mission: str,
    ) -> Tuple[Any, ...]:
        st = (sub_task or "")[:900]
        mm = (mutation_mission or "")[:400]
        if phase == "task":
            return ("task", st)
        return ("mutation", int(seq_index), st, mm)

    def _write_task_segments_json(self) -> None:
        payload = {
            "run_id": self.run_id,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "macro_step_end_inclusive_note": "step 與 interaction.log、[STEP nnnn] 及截圖 step_nnnn 一致",
            "segments": list(self._task_segments_closed),
            "current_segment": self._current_segment,
        }
        try:
            with open(self.task_segments_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[!] 寫入 task_segments.json 失敗：{e}")

    def _write_condition_model_json(self, model: Optional[Dict[str, Any]]) -> None:
        try:
            payload = {
                "run_id": self.run_id,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "condition_model": model or {},
            }
            with open(self.condition_model_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[!] 寫入 condition_model.json 失敗：{e}")

    def _write_mutation_attempts_json(self) -> None:
        try:
            payload = {
                "run_id": self.run_id,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "mutation_attempts": self.memory.mutation_attempts,
            }
            with open(self.mutation_attempts_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[!] 寫入 mutation_attempts.json 失敗：{e}")

    def _usage_payload(self) -> Dict[str, Any]:
        summary = self.agent.usage_summary() if hasattr(self.agent, "usage_summary") else {}
        return {
            "run_id": self.run_id,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "usage": summary,
        }

    def _write_usage_summary_json(self) -> Dict[str, Any]:
        payload = self._usage_payload()
        try:
            with open(self.usage_summary_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[!] Failed to write usage_summary.json: {e}")
        return payload

    def _attach_usage_to_report(self, report_path: str, usage_payload: Dict[str, Any]) -> None:
        try:
            path = Path(report_path)
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["usage"] = usage_payload.get("usage") or {}
                data["usage_summary_path"] = os.path.basename(self.usage_summary_path)
                path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print(f"[!] Failed to attach usage to final execution JSON: {e}")

    def _append_task_segment_log_closed(self, seg: Dict[str, Any]) -> None:
        try:
            sid = seg.get("segment_id")
            phase = seg.get("phase")
            a, b = seg.get("step_start"), seg.get("step_end")
            pos = seg.get("sequence_position") or "-"
            goal = (seg.get("sub_task") or "").replace("\n", " ").strip()
            if len(goal) > 220:
                goal = goal[:217] + "..."
            mm = seg.get("mutation_mission") or ""
            line = f"[segment {sid}] steps {a}–{b} | phase={phase} | seq={pos}\n"
            line += f"  goal: {goal}\n"
            if mm:
                mshort = mm.replace("\n", " ").strip()
                if len(mshort) > 160:
                    mshort = mshort[:157] + "..."
                line += f"  mutation_mission: {mshort}\n"
            meta = seg.get("mutation_meta") or {}
            if meta:
                rule = meta.get("mutation_rule") or "-"
                mtype = meta.get("mutation_type") or "-"
                mutated = ", ".join(str(x) for x in (meta.get("mutated_factors") or [])) or "-"
                preserved = ", ".join(str(x) for x in (meta.get("preserved_factors") or [])) or "-"
                line += f"  mutation_rule: {rule} | type: {mtype} | mutated: {mutated} | preserved: {preserved}\n"
            line += f"  reason: {seg.get('closed_reason') or '-'}\n\n"
            with open(self.task_segments_log_path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
        except Exception as e:
            print(f"[!] 追加 task_segments.log 失敗：{e}")

    def _append_task_mission_log_opened(self, seg: Dict[str, Any]) -> None:
        """Write the full mission/sub-task text once per segment for quick inspection."""
        try:
            sid = seg.get("segment_id")
            phase = seg.get("phase")
            pos = seg.get("sequence_position") or "-"
            step_start = seg.get("step_start")
            opened_at = seg.get("opened_at") or time.strftime("%Y-%m-%d %H:%M:%S")
            with open(self.task_missions_log_path, "a", encoding="utf-8") as f:
                f.write("-" * 72 + "\n")
                f.write(f"[segment {sid}] opened_at={opened_at} | step_start={step_start} | phase={phase} | seq={pos}\n")
                if phase == "mutation":
                    f.write("\n[MUTATION_MISSION]\n")
                    f.write(((seg.get("mutation_mission") or "").strip() or "-") + "\n")
                    meta = seg.get("mutation_meta") or {}
                    if meta:
                        f.write("\n[MUTATION_DETAILS]\n")
                        f.write(json.dumps(_compact_mutation_meta(meta), ensure_ascii=False, indent=2) + "\n")
                    f.write("\n[MUTATION_SUB_TASK]\n")
                else:
                    f.write("\n[TASK_SUB_TASK]\n")
                f.write(((seg.get("sub_task") or "").strip() or "-") + "\n\n")
                f.flush()
        except Exception as e:
            print(f"[!] 追加 task_missions.log 失敗：{e}")

    def _close_current_segment(self, step_end: int, reason: str) -> None:
        if self._current_segment is None:
            return
        seg = self._current_segment
        ss = int(seg.get("step_start", step_end))
        if step_end < ss:
            step_end = ss
        seg["step_end"] = step_end
        seg["closed_reason"] = reason
        seg["closed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        meta = seg.get("mutation_meta") or {}
        if meta.get("mutation_key"):
            status = {
                "crash": "crashed",
                "next_segment": "attempted",
                "run_finished": "attempted",
            }.get(reason, "attempted")
            self.memory.update_mutation_attempt_status(meta.get("mutation_key"), status)
            self._write_mutation_attempts_json()
        self._task_segments_closed.append(seg)
        self._append_task_segment_log_closed(seg)
        self._current_segment = None
        self._segment_active_key = None
        self._write_task_segments_json()

    def _start_segment_if_needed(
        self,
        step: int,
        *,
        phase: str,
        seq_index: int,
        seq_total: Optional[int],
        sub_task: str,
        mutation_mission: str,
        mutation_meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        key = self._segment_identity(phase, seq_index, sub_task, mutation_mission)
        if self._segment_active_key == key:
            return
        if self._segment_active_key is not None:
            self._close_current_segment(step - 1, reason="next_segment")
        self._segment_active_key = key
        self._segment_counter += 1
        pos = None
        if phase == "mutation" and seq_total is not None:
            pos = f"{seq_index + 1}/{seq_total}"
        self._current_segment = {
            "segment_id": self._segment_counter,
            "phase": phase,
            "step_start": step,
            "step_end": None,
            "sequence_index": seq_index if phase == "mutation" else None,
            "sequence_total": seq_total if phase == "mutation" else None,
            "sequence_position": pos,
            "sub_task": (sub_task or "")[:4000],
            "mutation_mission": (mutation_mission or "")[:3000] if phase == "mutation" else None,
            "mutation_meta": mutation_meta if phase == "mutation" else None,
            "opened_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if phase == "mutation" and mutation_meta:
            attempt = self.memory.record_mutation_attempt(
                mutation_meta,
                segment_id=self._segment_counter,
                status="planned",
            )
            if attempt:
                mutation_meta["mutation_key"] = attempt.get("mutation_key")
                self._current_segment["mutation_meta"] = mutation_meta
                self._write_mutation_attempts_json()
        self._append_task_mission_log_opened(self._current_segment)
        self._write_task_segments_json()

    def on_crash_detected(self, log_line: str):
        print(f"\n[🔥 CRASH] 檢測到系統異常/崩潰，停止循環。")
        print(f"[🔥 CRASH] 崩潰日誌前 500 字符:")
        print(log_line[:500] + "..." if len(log_line) > 500 else log_line)

        try:
            if self._current_segment is not None:
                self._close_current_segment(self.step_count, reason="crash")
        except Exception as e:
            print(f"[!] CRASH 時收尾任務分段失敗：{e}")

        self.is_running = False
        
        crash_report_path = os.path.join(self.screenshot_dir, f"../crash_{int(time.time())}.json")
        self.memory.export_trace(crash_report_path)
        
        crash_log_path = os.path.join(self.screenshot_dir, f"../crash_{int(time.time())}.log")
        try:
            with open(crash_log_path, 'w', encoding='utf-8') as f:
                f.write(log_line)
            print(f"[🔥 CRASH] 崩潰日誌已保存：{crash_log_path}")
        except Exception as e:
            print(f"[!] 保存崩潰日誌失敗：{e}")

    def _get_ui_hash(self, img_path: str) -> str:
        try:
            with open(img_path, "rb") as f: 
                return hashlib.md5(f.read()).hexdigest()
        except Exception as e:
            print(f"[!] 計算圖片 Hash 失敗：{e}")
            return "none"

    def _elapsed_seconds(self) -> float:
        if self.run_started_at is None:
            return 0.0
        return time.monotonic() - self.run_started_at

    def _time_limit_exceeded(self) -> bool:
        if self.max_minutes is None:
            return False
        return self._elapsed_seconds() >= self.max_minutes * 60.0

    def _stop_on_time_limit(self) -> None:
        elapsed = self._elapsed_seconds()
        print(
            f"[!] 已达运行时长上限 max_minutes={self.max_minutes:g} "
            f"（已运行 {elapsed / 60:.1f} 分钟），停止执行。",
            flush=True,
        )
        try:
            with open(self.interaction_log_path, "a", encoding="utf-8") as f:
                f.write(
                    f"\n[!] stopped_reason=max_minutes_exceeded "
                    f"limit={self.max_minutes:g}m elapsed={elapsed / 60:.1f}m\n"
                )
        except Exception as e:
            print(f"[!] 写入时长上限日志失败：{e}")
        try:
            if self._current_segment is not None:
                self._close_current_segment(self.step_count, reason="max_minutes_exceeded")
        except Exception as e:
            print(f"[!] 时长上限触发时收尾任务分段失败：{e}")
        self.is_running = False

    def run(self):
        self.run_started_at = time.monotonic()
        self.monitor.start()
        if self.suppress_soft_keyboard:
            self.device.suppress_soft_keyboard_hints()
        self._restart_target_app_for_clean_start()
        print(f"[*] 啟動測試流程")
        print(f"[*] 主線任務：{self.main_task}")
        if self.max_minutes:
            print(f"[*] 运行时长上限：{self.max_minutes:g} 分钟（与 --max-steps 同时生效，先到先停）")
        
        current_sequence: List[Dict[str, Any]] = []
        current_seq_index = 0
        current_mutation_mission = ""
        stable_condition_model: Optional[Dict[str, Any]] = None
        current_main_task_decomposition: Optional[List[Dict[str, Any]]] = None
        current_condition_factors: Optional[List[Dict[str, Any]]] = None
        current_global_mutation_rule: Optional[Dict[str, Any]] = None
        # --- [新增] 子任務步數監控 ---
        sub_task_step_count = 0 
        
        # --- 主線全局規劃（每轮 run 開始時一次；與變異 Analyzer 分解類似，供戰略參考）---
        if self.current_phase == "task" and not self.plan_steps:
            print("[*] 正在為主線任務生成業務規劃（Planning）…")
            if self.app_map:
                map_global_view = self.app_map.to_prompt_context(global_overview=True)
            else:
                map_global_view = (
                    "【應用地圖】：未提供。請僅根據原始任務拆解為 2～4 個高層步驟，"
                    "業務描述、不涉及具體座標或 resource-id；若有權限彈窗或首次啟動等前置，寫入 pre_conditions。"
                )
            self.global_plan_data = self.agent.predict_plan(self.main_task, map_global_view)
            self.global_plan_str = json.dumps(
                self.global_plan_data, indent=2, ensure_ascii=False
            )
            print(f"[*] 主線規劃完成:\n{self.global_plan_str}")

        try:
            step = 0
            while self.is_running and step < self.max_steps:
                if self._time_limit_exceeded():
                    self._stop_on_time_limit()
                    break
                step += 1
                self.step_count = step
                sub_task_step_count += 1 # 累加當前子任務步數
                
                tmp_img = os.path.join(self.screenshot_dir, f"step_{step:04d}.png")
                
                # 1. 環境感知
                try:
                    self.device.get_screenshot(tmp_img)
                    if not os.path.exists(tmp_img) or os.path.getsize(tmp_img) == 0:
                        raise Exception("無法獲取有效截圖")
                    vlm_img = self._make_grid_screenshot(tmp_img, self.grid_step)
                    curr_hash = self._get_ui_hash(tmp_img)
                    ui_changed = (curr_hash != self.last_page_hash)
                    self.last_page_hash = curr_hash
                    self.stuck_count = 0 if ui_changed else self.stuck_count + 1
                except Exception as e:
                    print(f"[!] 設備感知異常：{e}")
                    if not self.is_running: break
                    time.sleep(3)
                    continue

                activity = self.device.get_current_activity()
                current_unit = self._infer_current_unit(activity)
                if self.use_ui_semantic_map:
                    raw_ui_context = self.device.get_ui_context()
                    ui_context = _annotate_ui_context_delta(
                        self._previous_ui_context_for_delta,
                        raw_ui_context,
                        self.last_action,
                    )
                    self._previous_ui_context_for_delta = raw_ui_context
                else:
                    ui_context = UI_SEMANTIC_MAP_DISABLED_PLACEHOLDER
                    self._previous_ui_context_for_delta = ""

                map_global = "未提供"
                if self.app_map:
                    map_global = self.app_map.to_prompt_context(global_overview=True)
                    ui_context = f"{ui_context}\n\n{map_global}"

                analyzer_snapshot = None

                # 2.5 Plan Dispatch (highest priority if provided)
                if self.plan_steps:
                    # Ensure sequence view is backed by plan steps.
                    current_sequence = self.plan_steps
                    current_seq_index = self.plan_step_index
                    # If plan finished, stop.
                    if current_seq_index >= len(current_sequence):
                        print("[✅] Plan 已全部執行完成")
                        self.is_running = False
                        break

                # 3. Analyzer Decision (僅在沒有序列時觸發)
                if self.current_phase == "mutation" and (not current_sequence) and (not self.plan_steps):
                    print("\n[🧠 ANALYZER] 正在制定新的變異策略與原子任務序列...")
                    analysis_res = self.agent.predict_analyze(
                        main_task=self.main_task,
                        ledger_content=self.memory.get_ledger_for_llm(),
                        data_inventory=self.memory.get_data_state_for_llm(),
                        ui_context=ui_context,
                        app_map_global=map_global,
                        tested_subtasks=self.memory.get_tested_subtasks(),
                        condition_anchors=self.condition_anchors,
                        existing_condition_model=stable_condition_model,
                    )
                    stable_condition_model = _merge_condition_model(stable_condition_model, analysis_res)
                    stable_condition_model = _apply_condition_model_updates(
                        stable_condition_model,
                        analysis_res.get("condition_model_updates"),
                    )
                    self._write_condition_model_json(stable_condition_model)
                    analysis_res["main_task_decomposition"] = stable_condition_model.get("main_task_decomposition")
                    analysis_res["condition_factors"] = stable_condition_model.get("condition_factors")
                    current_mutation_mission = analysis_res.get("mutation_mission", "探索任務")
                    current_main_task_decomposition = analysis_res.get("main_task_decomposition")
                    current_condition_factors = analysis_res.get("condition_factors")
                    current_global_mutation_rule = analysis_res.get("mutation_rule")
                    current_sequence = analysis_res.get("sub_task_sequence", [])
                    if current_sequence:
                        seen_keys = {
                            item.get("mutation_key")
                            for item in self.memory.mutation_attempts
                            if item.get("mutation_key")
                        }
                        seen_factor_sigs = {
                            "+".join(str(x).strip() for x in (item.get("mutated_factors") or []) if str(x).strip())
                            for item in self.memory.mutation_attempts
                        }
                        exact_filtered = []
                        for item in current_sequence:
                            if not isinstance(item, dict):
                                exact_filtered.append(item)
                                continue
                            key = self.memory.mutation_key_from_meta(item)
                            if key and key in seen_keys:
                                print(f"[*] 跳过重复变异任务 mutation_key={key}")
                                continue
                            if key:
                                seen_keys.add(key)
                            exact_filtered.append(item)
                        novel_factor_items = []
                        for item in exact_filtered:
                            if not isinstance(item, dict):
                                novel_factor_items.append(item)
                                continue
                            factor_sig = "+".join(
                                str(x).strip()
                                for x in (item.get("mutated_factors") or [])
                                if str(x).strip()
                            )
                            if factor_sig and factor_sig in seen_factor_sigs:
                                continue
                            novel_factor_items.append(item)
                        skipped = len(exact_filtered) - len(novel_factor_items)
                        if skipped > 0:
                            print(f"[*] 跳过 {skipped} 个已尝试 factor 的相似变异任务")
                        current_sequence = novel_factor_items
                        if not current_sequence:
                            print("[*] Analyzer 仅返回重复变异任务；本轮无新的 mutation 可执行，停止。")
                            self.is_running = False
                            break
                        current_sequence.sort(
                            key=lambda item: _mutation_priority(item, current_condition_factors)
                            if isinstance(item, dict)
                            else 3
                        )
                    current_seq_index = 0
                    sub_task_step_count = 0 # 重置計數
                    seq_preview = []
                    for _it in (current_sequence or [])[:6]:
                        if isinstance(_it, dict):
                            seq_preview.append(
                                {
                                    "id": _it.get("id"),
                                    "goal": (_it.get("goal") or "")[:300],
                                    "mutation_rule": _it.get("mutation_rule"),
                                    "mutation_type": _it.get("mutation_type"),
                                    "mutation_selection": _it.get("mutation_selection"),
                                    "mutated_factors": _it.get("mutated_factors"),
                                    "preserved_factors": _it.get("preserved_factors"),
                                    "original_value": _it.get("original_value"),
                                    "mutated_value": _it.get("mutated_value"),
                                }
                            )
                    analyzer_snapshot = {
                        "mutation_mission": (analysis_res.get("mutation_mission") or "")[:800],
                        "analysis": (analysis_res.get("analysis") or "")[:2000],
                        "condition_model_ref": os.path.basename(self.condition_model_path),
                        "condition_model_updates": analysis_res.get("condition_model_updates"),
                        "mutation_rule": analysis_res.get("mutation_rule"),
                        "strategy": analysis_res.get("strategy"),
                        "sub_task_sequence_preview": seq_preview,
                        "sub_task_sequence_total": len(current_sequence or []),
                    }
                    if analysis_res.get("new_data_state"):
                        self.memory.update_data_state(analysis_res.get("new_data_state"))

                # 4. Task Dispatch
                current_mutation_meta: Optional[Dict[str, Any]] = None
                if self.current_phase == "mutation" and current_sequence:
                    curr_item = current_sequence[current_seq_index]
                    self.current_sub_task = curr_item.get("goal", "執行變異步驟")
                    current_mutation_meta = {
                        "condition_model_ref": os.path.basename(self.condition_model_path),
                        "global_mutation_rule": current_global_mutation_rule,
                        "mutation_selection": curr_item.get("mutation_selection"),
                        "id": curr_item.get("id", current_seq_index + 1),
                        "mutation_rule": curr_item.get("mutation_rule", ""),
                        "mutation_type": curr_item.get("mutation_type", ""),
                        "mutated_factors": curr_item.get("mutated_factors", []),
                        "preserved_factors": curr_item.get("preserved_factors", []),
                        "original_value": curr_item.get("original_value", ""),
                        "current_value": curr_item.get("current_value", "")
                        or (curr_item.get("mutation_selection") or {}).get("current_value", ""),
                        "mutated_value": curr_item.get("mutated_value", ""),
                        "mutation_basis": curr_item.get("mutation_basis", ""),
                        "evidence_used": curr_item.get("evidence_used", []),
                        "target_activity": curr_item.get("target_activity", ""),
                    }
                    current_mutation_meta["factor_definitions"] = _factor_definitions_for_meta(
                        current_condition_factors,
                        current_mutation_meta,
                    )
                elif self.current_phase == "task":
                    self.current_sub_task = self.main_task

                # 4b/task segments：主線與變子任務對應宏步 step 區間（task_segments.json / .log）
                _seq_total = len(current_sequence) if current_sequence else None
                _seq_i = (
                    current_seq_index
                    if self.current_phase == "mutation" and current_sequence
                    else 0
                )
                _st_seg = str(self.current_sub_task or "")
                if self.current_phase == "mutation" and not _st_seg.strip():
                    _st_seg = "（等待變異序列 / Analyzer）"
                self._start_segment_if_needed(
                    step,
                    phase=self.current_phase,
                    seq_index=_seq_i,
                    seq_total=_seq_total,
                    sub_task=_st_seg,
                    mutation_mission=current_mutation_mission,
                    mutation_meta=current_mutation_meta,
                )

                # If running on external plan, enrich the step context
                plan_operation_plan = f"Mission: {current_mutation_mission}"
                plan_current_step = f"Step {current_seq_index + 1}: {self.current_sub_task}"
                if self.current_phase == "mutation" and current_sequence:
                    step_obj = current_sequence[current_seq_index]
                    plan_operation_plan = json.dumps(
                        {
                            "mission": current_mutation_mission,
                            "mutation_step": {
                                "id": step_obj.get("id", current_seq_index + 1),
                                "goal": step_obj.get("goal", ""),
                                "mutation_rule": step_obj.get("mutation_rule", ""),
                                "mutation_type": step_obj.get("mutation_type", ""),
                                "mutation_selection": step_obj.get("mutation_selection"),
                                "mutated_factors": step_obj.get("mutated_factors", []),
                                "preserved_factors": step_obj.get("preserved_factors", []),
                                "original_value": step_obj.get("original_value", ""),
                                "current_value": step_obj.get("current_value", ""),
                                "mutated_value": step_obj.get("mutated_value", ""),
                                "mutation_basis": step_obj.get("mutation_basis", ""),
                                "evidence_used": step_obj.get("evidence_used", []),
                                "target_activity": step_obj.get("target_activity", ""),
                            },
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                if self.plan_steps and current_sequence:
                    step_obj = current_sequence[current_seq_index]
                    actions = step_obj.get("actions", [])
                    expected_activity = step_obj.get("expected_activity", "")
                    plan_operation_plan = json.dumps(
                        {
                            "task_goal": (self.main_task or ""),
                            "plan_step": {
                                "step_id": step_obj.get("step_id", current_seq_index + 1),
                                "goal": step_obj.get("goal", ""),
                                "expected_activity": expected_activity,
                                "actions": actions,
                            },
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    plan_current_step = f"PlanStep {step_obj.get('step_id', current_seq_index + 1)}: {step_obj.get('goal', '')}"

                # 5. Predict Execute
                stuck_hint = "\n【⚠️ 警告：界面已連續多幀無變化】" if self.stuck_count >= 3 else ""
                dup_hint = ""
                if self.same_action_count >= 1:
                    dup_hint = (
                        "\n【⚠️ 重複動作警告：上一步 action 已与更早一步完全相同；"
                        "若目标疑似置灰或點擊後界面無變化，本步禁止再輸出同一座標 Tap，"
                        "须改爲 Swipe（列表區內）、LongPress、Back，或換用地圖中與當前子任務一致的其它座標。】"
                    )
                # 變異/主線共用：靜態應用地圖文本（供 EXECUTOR prompt「全局應用地圖」區塊）
                exec_app_map_txt = (
                    self.app_map.to_prompt_context(global_overview=True)
                    if self.app_map
                    else "未提供"
                )
                res = self.agent.predict_execute(
                    sub_task=str(self.current_sub_task) + stuck_hint + dup_hint,
                    phase=self.current_phase,
                    screenshot_path=vlm_img,
                    ui_context=ui_context,
                    current_activity=activity,
                    global_plan=self.global_plan_str, 
                    history_summary=self.memory.get_task_summary(),
                    subspace_history=self.memory.get_subspace_history(),
                    operation_plan=plan_operation_plan, 
                    current_step=plan_current_step,
                    app_map=exec_app_map_txt,
                    test_account_context=self.test_account_mission_block,
                )

                # 6. Execute Action
                action_result = "未执行"
                if res and res.get("action"):
                    current_action = res.get("action")
                    print(f"    └─ 動作：{current_action} (子任務進度: {sub_task_step_count}/15)")
                    
                    if current_action == self.last_action:
                        self.same_action_count += 1
                    else:
                        self.same_action_count = 0
                        self.last_action = current_action
                    
                    try:
                        self.device.execute(current_action)
                        action_result = "执行成功"
                    except Exception as e:
                        action_result = f"执行失败：{e}"
                    
                    self.memory.record_step(
                        subspace=res.get("subspace_name", activity), 
                        activity=activity, 
                        vlm_res=res, 
                        img_path=tmp_img,
                        is_mutation=(self.current_phase == "mutation"),
                        sub_task=self.current_sub_task
                    )
                elif res:
                    action_result = "模型未输出可执行 action"
                else:
                    action_result = "VLM 返回空或非 JSON"

                self._append_step_interaction_log(
                    step=step,
                    phase=self.current_phase,
                    activity=activity,
                    current_unit=current_unit or "",
                    sub_task=str(self.current_sub_task or ""),
                    screenshot_path=tmp_img,
                    res=res if isinstance(res, dict) else None,
                    adb_result=action_result,
                    analyzer_note=analyzer_snapshot,
                )
                # --- 強化版熔斷與步數超限檢查 ---
                full_history = self.memory.get_subspace_history()
                
                # 判定條件：A. 子任務步數超過 15 | B. 連續重複同一 action（滑動 10 次、其它動作更短；計數不依賴截圖 hash）| C. Agent 判定死循環
                is_stuck_by_agent = False
                if len(full_history) >= 3:
                    history_actions = [h.get('vlm_res', {}).get('action') for h in full_history[-5:] if h.get('vlm_res')]
                    is_stuck_by_agent = self.agent.check_if_stuck(history_actions)

                _dup_thr = (
                    DUP_FUSE_THRESHOLD_SWIPE
                    if _action_string_is_swipe(self.last_action)
                    else DUP_FUSE_THRESHOLD_NON_SWIPE
                )
                _dup_action = self.same_action_count >= _dup_thr
                if sub_task_step_count >= 15 or _dup_action or is_stuck_by_agent:
                    if sub_task_step_count >= 15:
                        reason = "步數超限"
                    elif _dup_action:
                        if _action_string_is_swipe(self.last_action):
                            reason = "連續重複同一滑動（≥10次）"
                        else:
                            reason = "連續重複同一動作"
                    else:
                        reason = "邏輯死循環"
                    print(f"[🔥] 觸發熔斷 ({reason})！嘗試跳轉至下一子任務...")

                    fuse_diagnosis: Optional[Dict[str, Any]] = None
                    _all_step_records = self.memory.navigation_trace + self.memory.mutation_ledger
                    _all_step_records.sort(key=lambda x: x.get("timestamp", 0))
                    hist_actions = [
                        h.get("vlm_res", {}).get("action")
                        for h in _all_step_records[-12:]
                        if h.get("vlm_res")
                    ]
                    hist_actions = [a for a in hist_actions if a]
                    try:
                        _line_cap = int(
                            os.environ.get("FUSE_REFLECT_TRAIL_STEP_LINE_CAP", "1200")
                        )
                        _max_seg = int(os.environ.get("FUSE_REFLECT_TRAIL_MAX_SEGMENTS", "0"))
                        _trail = self.memory.get_execution_trail_for_fuse_reflect(
                            step_line_cap=max(200, _line_cap),
                            max_segments=max(0, _max_seg),
                        )
                    except Exception:
                        _trail = ""
                    disable_fr = os.environ.get("EXECUTOR_DISABLE_FUSE_REFLECT", "").strip().lower() in (
                        "1",
                        "true",
                        "yes",
                    )
                    if not disable_fr:
                        try:
                            fuse_diagnosis = self.agent.diagnose_fuse(
                                fuse_rule_reason=reason,
                                screenshot_path=tmp_img,
                                activity=activity or "",
                                sub_task=str(self.current_sub_task or ""),
                                last_action=self.last_action,
                                recent_actions=hist_actions,
                                sub_task_step_count=sub_task_step_count,
                                same_action_count=self.same_action_count,
                                stuck_count=self.stuck_count,
                                ui_context=ui_context or "",
                                execution_trail_text=_trail,
                            )
                        except Exception as e:
                            fuse_diagnosis = {
                                "fuse_rule": reason,
                                "category": "unclear_or_other",
                                "primary_cause": f"diagnose_fuse 异常：{e}",
                                "evidence_from_screenshot": "",
                                "confidence": "low",
                                "error_inference_consolidation": "",
                                "diagnose_error": True,
                            }
                            print(f"[!] 熔斷診斷异常：{e}")
                        self.memory.set_last_fuse_diagnosis(fuse_diagnosis)
                        self._append_fuse_reflection_log(
                            executor_step=step,
                            fuse_rule_reason=reason,
                            screenshot_path=tmp_img,
                            diagnosis=fuse_diagnosis,
                        )
                    else:
                        self._append_fuse_reflection_log(
                            executor_step=step,
                            fuse_rule_reason=reason,
                            screenshot_path=tmp_img,
                            diagnosis=None,
                        )
                    self.memory.set_last_failure_context(
                        {
                            "executor_step": step,
                            "phase": self.current_phase,
                            "failure_reason": reason,
                            "activity": activity or "",
                            "current_unit": current_unit or "",
                            "current_sub_task": str(self.current_sub_task or ""),
                            "last_action": self.last_action,
                            "recent_actions": hist_actions[-8:],
                            "sub_task_step_count": sub_task_step_count,
                            "same_action_count": self.same_action_count,
                            "stuck_count": self.stuck_count,
                            "fuse_diagnosis": fuse_diagnosis,
                            "last_ui_context_note": (
                                "最后页面 UI Map 只表示失败时设备所处的局部状态。"
                                "它可用于判断阻塞、弹窗、刚出现的控件和刚失败的动作，"
                                "但不是全局 GUI 能力边界。"
                            ),
                            "last_ui_context": (ui_context or "")[
                                : int(os.environ.get("EXECUTOR_FAILURE_UI_CONTEXT_MAX_CHARS", "4000"))
                            ],
                            "execution_trail_excerpt": (_trail or "")[:8000],
                        }
                    )
                    if not (self.current_phase == "mutation" and current_sequence):
                        if self._try_dependency_mission_revision(
                            fuse_diagnosis=fuse_diagnosis,
                            fuse_rule_reason=reason,
                        ):
                            print(
                                "[*] 依賴反思已改寫主任務，保留當前界面繼續主線；步數計數已重置"
                            )
                            sub_task_step_count = 0
                            self.same_action_count = 0
                            self.stuck_count = 0
                            time.sleep(3)
                            continue

                    self.device.force_stop(self.target_package)
                    time.sleep(1)
                    self.device.launch_app(self.target_package, self.launch_activity)
                    
                    # --- 關鍵修正：進入下一個子任務而非重新開始 ---
                    if self.current_phase == "mutation" and current_sequence:
                        current_seq_index += 1
                        if self.plan_steps:
                            self.plan_step_index = current_seq_index
                        sub_task_step_count = 0 # 重置步數計數
                        self.same_action_count = 0
                        self.stuck_count = 0
                        
                        if current_seq_index >= len(current_sequence):
                            print("[✅] 所有子任務已嘗試，請求 Analyzer 重新規劃")
                            # If plan-driven, we are done; otherwise ask analyzer for next batch.
                            if self.plan_steps:
                                self.is_running = False
                            else:
                                current_sequence = [] # 只有序列跑完才請求重新規劃
                            self.current_sub_task = None
                    else:
                        print("[!] 主任務熔斷，切換至變異模式")
                        self.current_phase = "mutation"
                        current_sequence = []
                        self.current_sub_task = None
                        self.global_plan_data = {}
                        self.global_plan_str = ""

                    time.sleep(3)
                    continue 

                # 7. State Transition (正常完成)
                if res.get("finished"):
                    if self.current_phase == "task":
                        if self.fuzz_enabled:
                            print(f"[*] 主線任務完成，轉入變異階段")
                            self.current_phase = "mutation"
                            current_sequence = []
                            self.current_sub_task = None
                            self.global_plan_data = {}
                            self.global_plan_str = ""
                        else:
                            self.is_running = False
                    else:
                        current_seq_index += 1
                        if self.plan_steps:
                            self.plan_step_index = current_seq_index
                        sub_task_step_count = 0 # 正常完成也要重置計數
                        if current_seq_index >= len(current_sequence):
                            print(f"[✅] 變異序列完成：{current_mutation_mission}")
                            current_sequence = [] 
                            self.current_sub_task = None 
                        else:
                            print(f"[*] 步驟完成，繼續序列...")

                time.sleep(2)

        except Exception: 
            traceback.print_exc()
        finally: 
            self.cleanup()

    def cleanup(self):
        print("[*] 執行清理程序...")
        self.monitor.stop()

        try:
            if self._current_segment is not None:
                self._close_current_segment(self.step_count, reason="run_finished")
        except Exception as e:
            print(f"[!] 收尾任務分段失敗：{e}")

        try:
            with open(self.interaction_log_path, 'a', encoding='utf-8') as f:
                f.write("\n" + "=" * 80 + "\n")
                f.write(f"结束时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write(f"总步数：{self.step_count}\n")
                if self.run_started_at is not None:
                    f.write(f"总耗时：{self._elapsed_seconds() / 60:.1f} 分钟\n")
                if self.max_minutes:
                    f.write(f"时长上限：{self.max_minutes:g} 分钟\n")
                f.write(
                    f"任務分段：{os.path.basename(self.task_segments_path)} / "
                    f"{os.path.basename(self.task_segments_log_path)} / "
                    f"{os.path.basename(self.task_missions_log_path)}\n"
                )
                f.write("=" * 80 + "\n")
            print(f"[✅] 交互日志已保存：{self.interaction_log_path}")
            print(f"[✅] 任務分段索引：{self.task_segments_path}")
        except Exception as e:
            print(f"[!] 保存交互日志失败：{e}")
        
        report_path = os.path.join(self.screenshot_dir, f"../final_execution_{int(time.time())}.json")
        self.memory.export_trace(report_path)
        usage_payload = self._write_usage_summary_json()
        self._attach_usage_to_report(report_path, usage_payload)
        totals = ((usage_payload.get("usage") or {}).get("totals") or {})
        try:
            with open(self.interaction_log_path, "a", encoding="utf-8") as f:
                f.write(
                    "\n[USAGE]\n"
                    f"summary={os.path.basename(self.usage_summary_path)}\n"
                    f"calls={totals.get('calls', 0)} "
                    f"total_tokens={totals.get('total_tokens', 0)} "
                    f"prompt_tokens={totals.get('prompt_tokens', 0)} "
                    f"completion_tokens={totals.get('completion_tokens', 0)} "
                    f"cost_usd={float(totals.get('cost_usd') or 0.0):.6f}\n"
                )
        except Exception as e:
            print(f"[!] Failed to append usage to interaction log: {e}")
        print(f"[*] Usage summary: {self.usage_summary_path}")
