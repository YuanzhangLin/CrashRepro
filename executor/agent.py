# executor/agent.py
import json
import re
import os
import sys
import base64 
from typing import List, Dict, Any, Optional
from openai import OpenAI
try:
    from model_config import load_model_config
    from usage_tracker import UsageTracker, price_for_model
except ImportError:  # pragma: no cover - supports package-style imports
    from src.model_config import load_model_config
    from src.usage_tracker import UsageTracker, price_for_model

# 从外部文件导入所有拆分后的组件
from executor.prompts.analyzer import ANALYZER_SYSTEM_PROMPT
from executor.prompts.executor import EXECUTOR_SYSTEM_PROMPT
from executor.prompts.mission import MISSION_SYSTEM_PROMPT # 对应你的主任务 Prompt
from executor.prompts.strategy import MUTATION_STRATEGIES
from executor.prompts.planner import PLANNER_SYSTEM_PROMPT
from executor.prompts.fuse_reflect import FUSE_REFLECT_SYSTEM_PROMPT

_UI_MAP_LINE_RE = re.compile(
    r"^\s*-\s*(.+?):\s*\[(?:clickable|static)\]\s*pos=\[(\d+)\s*,\s*(\d+)\]",
    re.MULTILINE,
)


def _label_strong_enough_for_align(label: str) -> bool:
    s = (label or "").strip().rstrip(":")
    low = s.lower()
    # 過短但在地圖中常見為主操作控件，仍允許做標籤對齊
    if low in frozenset(
        {"add", "fab", "ok", "done", "yes", "no", "save", "camera", "back", "deckpickerhoriz"}
    ):
        return True
    if not s or s in ("[View]", "[Clickable]"):
        return False
    if s.startswith("[ID]"):
        return len(s) >= 12
    if " " in s:
        return len(s) >= 4
    return len(s) >= 6


def _thinking_coords_newest_pairs(thinking_txt: str) -> list[tuple[int, int]]:
    """從 thinking 抽取 (x,y)；先 pos=[x,y]，再泛指 [x,y]（如「坐标为 [267,379]」）。去重並保持出現順序。"""
    out: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()

    def _push(xy: tuple[int, int]) -> None:
        if xy not in seen:
            seen.add(xy)
            out.append(xy)

    for a, b in re.findall(r"pos=\[\s*(\d+)\s*,\s*(\d+)\s*\]", thinking_txt):
        _push((int(a), int(b)))

    bracket_re = r"(?<!\])\[\s*(\d+)\s*[,，]\s*(\d+)\s*\](?!\d)"
    for a, b in re.findall(bracket_re, thinking_txt):
        _push((int(a), int(b)))

    return out


_UI_MAP_DISABLED_PREFIX = "（本运行未注入 UI 语义地图"  # 與 executor.core.UI_SEMANTIC_MAP_DISABLED_PLACEHOLDER 首行一致


def _align_tap_action_with_ui_map(
    res: Dict[str, Any],
    ui_context: str,
    intent_text: str,
) -> Dict[str, Any]:
    """
    校正 Tap：① thinking 中 pos=[x,y] 或中文描述里的「[x,y]」（若地圖含該 pos）；
    ② intent 唯一定位到地圖某標籤行（並在多命中時過濾僅由「XXX 主界面」帶出的應用名）。
    EXECUTOR_DISABLE_TAP_ALIGN=1 可關閉。
    """
    if os.environ.get("EXECUTOR_DISABLE_TAP_ALIGN", "").strip().lower() in ("1", "true", "yes"):
        return res
    action = res.get("action") or ""
    if "Tap" not in action:
        return res
    m_coord = re.search(r"element=\[(\d+)\s*,\s*(\d+)\]", action)
    if not m_coord:
        return res
    cur_x, cur_y = int(m_coord.group(1)), int(m_coord.group(2))

    ui_blob = ui_context or ""
    if (ui_blob.strip().startswith(_UI_MAP_DISABLED_PREFIX)):
        return res

    thinking_txt = res.get("thinking") or ""
    for tx, ty in reversed(_thinking_coords_newest_pairs(thinking_txt)):
        if not re.search(rf"pos=\[{tx}\s*,\s*{ty}\]", ui_blob):
            continue
        if (tx, ty) == (cur_x, cur_y):
            return res
        new_action = re.sub(
            r"element=\[\d+\s*,\s*\d+\]",
            f"element=[{tx}, {ty}]",
            action,
            count=1,
        )
        print(
            f"[*] Tap 座標已按 thinking 中的坐标/pos 校正：[{tx},{ty}]"
            f"（模型 action 原為 [{cur_x},{cur_y}]）"
        )
        out = dict(res)
        out["action"] = new_action
        return out

    pool: List[tuple[str, int, int]] = []
    for mm in _UI_MAP_LINE_RE.finditer(ui_context or ""):
        label, sx, sy = mm.group(1).strip(), int(mm.group(2)), int(mm.group(3))
        if not _label_strong_enough_for_align(label):
            continue
        pool.append((label, sx, sy))

    hint = (intent_text or "").lower()
    if not hint.strip():
        return res

    matched = [(lab, sx, sy) for lab, sx, sy in pool if lab.lower() in hint]
    # 「當前頁為 AnkiDroid 主界面」會讓標籤 AnkiDroid 誤命中；若有其它控件也命中則優先扔掉應用名
    lows = [m[0].strip().rstrip(":").lower() for m in matched]
    if len(matched) > 1 and "ankidroid" in lows:
        matched = [m for m in matched if m[0].strip().rstrip(":").lower() != "ankidroid"]
    if len(matched) != 1:
        return res

    lab, sx, sy = matched[0]
    if (sx, sy) == (cur_x, cur_y):
        return res

    new_action = re.sub(
        r"element=\[\d+\s*,\s*\d+\]",
        f"element=[{sx}, {sy}]",
        action,
        count=1,
    )
    print(
        f"[*] Tap 座標已按 UI 地圖校正：「{lab}」pos=[{sx},{sy}]"
        f"（模型原 [{cur_x},{cur_y}]）"
    )
    out = dict(res)
    out["action"] = new_action
    return out

class PhoneAgent:
    def __init__(self, secrets: Dict[str, Any], model_section: Optional[str] = None):
        """
        初始化 Agent，配置 VLM 客户端
        """
        self.model_section, qwen_cfg = load_model_config(
            secrets,
            section=model_section,
            default_section_key="default_vlm_section",
            fallback_section="qwen-vl-max",
        )
        self.qwen_client = OpenAI(
            api_key=qwen_cfg.get("api_key"), 
            base_url=qwen_cfg.get("base_url")
        )
        self.qwen_model = qwen_cfg.get("model")
        self.qwen_cfg = qwen_cfg
        self.max_tokens = qwen_cfg.get("max_tokens")
        self.usage_tracker = UsageTracker(label=f"executor:{self.model_section}")

    def _completion_kwargs(self) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {}
        if self.max_tokens is not None:
            kwargs["max_tokens"] = int(self.max_tokens)
        return kwargs

    def _call_vlm(self, system_prompt: str, user_content: List[Dict[str, Any]], 
                  screenshot_path: str = None, stage: str = "executor_vlm") -> Dict[str, Any]:
        """
        统一的 VLM 调用接口，支持从路径按需加载图片
        """
        try:
            image_payload = []
            if screenshot_path and os.path.exists(screenshot_path):
                try:
                    with open(screenshot_path, "rb") as f:
                        img_b64 = base64.b64encode(f.read()).decode("utf-8")
                    image_payload = [
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}", "detail": "high"}}
                    ]
                except Exception as e:
                    print(f"[!] 加载当前截图失败：{screenshot_path}, {e}")
            
            full_user_content = user_content + image_payload
            
            response = self.qwen_client.chat.completions.create(
                model=self.qwen_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": full_user_content}
                ],
                response_format={"type": "json_object"},
                temperature=0.0,
                **self._completion_kwargs(),
            )
            self.usage_tracker.record(
                stage=stage,
                model=self.qwen_model,
                response=response,
                price=price_for_model(self.qwen_model, self.qwen_cfg.get("pricing_usd_per_m_tokens")),
                meta={"section": self.model_section, "has_screenshot": bool(screenshot_path)},
            )
            raw = response.choices[0].message.content
            
            match = re.search(r'\{.*\}', raw, re.DOTALL)
            return json.loads(match.group(0)) if match else json.loads(raw)
        except Exception as e:
            print(f"[!] VLM API 调用或解析异常：{e}")
            return {}

    def usage_summary(self) -> Dict[str, Any]:
        return self.usage_tracker.summary()

    # =========================================================================
    # 第一层：分析器 (Analyzer) - 负责战术规划
    # =========================================================================
    def predict_analyze(self, main_task: str, ledger_content: str, data_inventory: str, 
                        ui_context: str, app_map_global: str = None, 
                        tested_subtasks: str = None,
                        extra_context: Optional[str] = None,
                        condition_anchors: Optional[Dict[str, Any]] = None,
                        existing_condition_model: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        战略决策：基于变异账本和数据状态，生成下一步的变异子任务。
        
        Args:
            main_task: 原始主线任务描述
            ledger_content: 已执行的变异尝试记录
            data_inventory: 当前 App 中的数据状态描述（自然语言）
            ui_context: 当前屏幕的 UI 语义地图
            app_map_global: AIST 应用地图全局概览
            tested_subtasks: 已测试的子任务列表
        """
        print('\n' + '='*30 + ' [🧠 ANALYZER PHASE] ' + '='*30)
        print(f"[*] 主任务：{main_task[:80]}{'...' if len(main_task) > 80 else ''}")
        print(f"[*] 数据状态：{data_inventory[:60]}{'...' if len(data_inventory) > 60 else ''}")
        
        # 1. 构造系统提示词
        system_prompt = ANALYZER_SYSTEM_PROMPT.format(
            task=main_task,
            mutation_strategies=MUTATION_STRATEGIES,
            ledger_content=ledger_content,
            tested_subtasks=tested_subtasks or "暫無已測試任務",
            data_inventory=data_inventory,
            app_map_global=app_map_global or "未提供"
        )
        
        # 2. 构造用户内容
        fuse_block = (extra_context or "").strip()
        user_content_items: List[Dict[str, Any]] = [
            {"type": "text", "text": f"【已測試清單】：\n{tested_subtasks}"},
            {"type": "text", "text": "⚠️ 禁止生成與【已測試清單】重複或高度相似的子任務。如果已經創建過日誌，請嘗試變異輸入內容或執行主線任務。"},
        ]
        if condition_anchors:
            user_content_items.insert(
                0,
                {
                    "type": "text",
                    "text": (
                        "【最高优先级：Crash Condition Anchors】\n"
                        "下面是第一阶段 analyzer 从 outputs/<case>.json 中提取出的结构化条件锚点。"
                        "生成 mutation 时必须先拆解主任务 main_task_decomposition，"
                        "再抽取 condition_factors 条件因子，然后按规则选择变异："
                        "优先 single_condition（一次只变异一个 factor 并保留其他关键 factor 与 oracle），"
                        "单条件覆盖差不多后再使用 combination，最后才允许 free_explore。"
                        "每条子任务必须写明 mutation_rule、mutation_type、mutated_factors、"
                        "preserved_factors、original_value、mutated_value。"
                        "条件内容只能来自输入锚点、任务、地图、代码证据或账本，不得硬编码某个具体 case。"
                        "只有在这些条件不可达时，才把 fuse 诊断作为导航或可达性修正线索。\n"
                        f"{json.dumps(condition_anchors, ensure_ascii=False, indent=2)}"
                    ),
                },
            )
        if existing_condition_model:
            user_content_items.insert(
                1 if condition_anchors else 0,
                {
                    "type": "text",
                    "text": (
                        "【Existing Condition Model｜必须沿用】\n"
                        "下面是本 run 已建立的稳定条件模型。后续 analyzer 必须复用这些 "
                        "step_id / factor_id，不得重新编号、重命名或改变已有 factor 的 "
                        "type / original_value / source。original_value 表示原始主任务或 "
                        "原始 crash anchor 的值，不得改成 current_value 或 mutated_value。"
                        "后续不要重复输出完整 condition model；只在 condition_model_updates "
                        "中输出新增/更新。如果没有新增或更新，condition_model_updates=[]。"
                        "若需要新条件，只能追加新的 factor，并说明新证据。\n"
                        f"{json.dumps(existing_condition_model, ensure_ascii=False, indent=2)}"
                    ),
                },
            )
        if fuse_block:
            user_content_items.insert(
                (1 if condition_anchors else 0) + (1 if existing_condition_model else 0),
                {
                    "type": "text",
                    "text": (
                        f"{fuse_block}\n\n"
                        "请把上述最近一次熔断诊断仅视为 execution blocker（执行阻塞线索），"
                        "用于修正可达性、导航路径、依赖开关或前置数据。"
                        "不得把它直接替代原始 crash root cause。"
                        "如果熔断表象与原始 crash 条件冲突，必须优先继承原始 crash anchor。"
                    ),
                },
            )

        user_content = user_content_items
                
        # 3. 调用 VLM 获取分析结果
        res = self._call_vlm(system_prompt, user_content, stage="executor_analyzer")
        
        # 4. 兜底逻辑
        if not res:
            print("[!] Analyzer 响应为空，返回默认探索任务")
            return {
                "analysis": "VLM 响应异常，执行保守探索策略",
                "sub_task": "探索当前页面的可交互元素，尝试点击或滑动",
                "fuzz_goal": "发现未覆盖的交互路径"
            }

        # New analyzer protocol uses sub_task_sequence as the executable surface.
        # Keep the legacy sub_task field populated so older dispatch/logging code
        # does not fall back to generic exploration when the sequence is present.
        if not res.get("sub_task"):
            seq = res.get("sub_task_sequence") or []
            if seq and isinstance(seq[0], dict) and seq[0].get("goal"):
                res["sub_task"] = seq[0].get("goal")
        
        # 5. 验证返回字段完整性
        required_fields = ["analysis", "sub_task", "fuzz_goal"]
        missing = [f for f in required_fields if f not in res]
        if missing:
            print(f"[!] Analyzer 返回缺失字段：{missing}，尝试补全")
            res.setdefault("analysis", "未提供详细分析")
            res.setdefault("sub_task", "继续探索当前功能")
            res.setdefault("fuzz_goal", "触发潜在异常")
        
        # 6. 打印结构化日志
        print(f"[*] 📊 分析结论：{res.get('analysis', '无')[:100]}{'...' if len(res.get('analysis', '')) > 100 else ''}")
        if res.get("main_task_decomposition"):
            print(f"[*] 🧩 主任务拆解：{json.dumps(res.get('main_task_decomposition'), ensure_ascii=False)[:500]}")
        if res.get("condition_factors"):
            print(f"[*] 🧭 条件因子：{json.dumps(res.get('condition_factors'), ensure_ascii=False)[:700]}")
        if res.get("mutation_rule"):
            print(f"[*] 📐 变异规则：{json.dumps(res.get('mutation_rule'), ensure_ascii=False)[:300]}")
        seq = res.get("sub_task_sequence") or []
        selections = [
            {
                "id": item.get("id"),
                "mutation_selection": item.get("mutation_selection"),
                "mutated_factors": item.get("mutated_factors"),
                "mutated_value": item.get("mutated_value"),
            }
            for item in seq[:5]
            if isinstance(item, dict)
        ]
        if selections:
            print(f"[*] 🎚️ 子任务变异选择：{json.dumps(selections, ensure_ascii=False)[:700]}")
        print(f"[*] 🎯 拟定子任务：{res.get('sub_task', '无')}")
        print(f"[*] 🧪 变异目标：{res.get('fuzz_goal', '无')}")
        print('='*80)
        
        return res

    # =========================================================================
    # 第二层：执行器 (Executor) - 负责具体动作执行
    # =========================================================================
    def predict_execute(self, 
                        sub_task: str, 
                        phase: str, 
                        screenshot_path: str,
                        ui_context: str, 
                        history_summary: str, 
                        global_plan: str = None,
                        current_activity: str = None, 
                        subspace_history: List[Dict[str, Any]] = None,
                        current_unit: str = None,
                        operation_plan: str = None,
                        current_step: str = None,
                        app_map: Optional[str] = None,
                        test_account_context: str = "",
                        ) -> Dict[str, Any]:
        """
        战术执行：专注于完成 sub_task 指令。
        """
        # 1. 构造历史决策上下文
        text_histories = [item['text'] for item in subspace_history] if subspace_history else []
        history_context = "\n\n".join(text_histories) if text_histories else "无历史操作纪录。"
        ta_ctx = (test_account_context or "").strip()
        if not ta_ctx:
            ta_ctx = "（本 case 未配置 test_account）"

        # 2. 核心逻辑：区分【主任务模式】与【变异模式】
        if phase == "mutation":
            print(f"\n🚩 [EXECUTION] 模式：变异测试 | 子任务：{sub_task[:60]}{'...' if len(sub_task) > 60 else ''}")
            if current_unit:
                print(f"[*] 📍 当前组件：{current_unit}")
            system_prompt = EXECUTOR_SYSTEM_PROMPT.format(
                current_activity=current_activity or "未知 Activity",
                global_plan=global_plan or "暫無全局規劃", # 注入規劃
                sub_task=sub_task,
                operation_plan=operation_plan or "暂无操作规划\n",
                current_step=current_step or "未知步骤\n",
                history_context=history_context,
                ui_context=ui_context,
                app_map_global=app_map,
                test_account_context=ta_ctx,
            )
        else:
            print(f"\n🚀 [EXECUTION] 模式：运行主任务 | 任务内容：{sub_task[:60]}{'...' if len(sub_task) > 60 else ''}")
            if current_unit:
                print(f"[*] 📍 当前组件：{current_unit}")
            system_prompt = MISSION_SYSTEM_PROMPT.format(
                task=sub_task,
                history_context=history_context,
                ui_context=ui_context,
                global_plan=(global_plan or "（未生成全局規劃，僅依核心任務執行。）").strip(),
                test_account_context=ta_ctx,
            )

        # 3. 构造多模态 Payload
        user_content = [
            {"type": "text", "text": f"当前目标：{sub_task}\n轨迹摘要：{history_summary}"}
        ]
        
        # 注入历史截图
        if subspace_history:
            for i, item in enumerate(subspace_history):
                user_content.append({"type": "text", "text": f"--- 历史截图 Step {i+1} ---"})
                if "img_path" in item and os.path.exists(item["img_path"]):
                    try:
                        with open(item["img_path"], "rb") as f:
                            hist_b64 = base64.b64encode(f.read()).decode("utf-8")
                        user_content.append({
                            "type": "image_url", 
                            "image_url": {"url": f"data:image/png;base64,{hist_b64}", "detail": "low"}
                        })
                    except Exception as e:
                        print(f"[!] 加载历史截图失败：{item.get('img_path', 'unknown')}, {e}")
                else:
                    user_content.append({"type": "text", "text": "[图片不可用]"})

        print('################ system_prompt ')
        n_sp = len(system_prompt)
        n_ui = len(ui_context)
        preview = int(os.environ.get("EXECUTOR_PROMPT_PREVIEW_CHARS", "5000"))
        tail_preview = int(os.environ.get("EXECUTOR_PROMPT_TAIL_PREVIEW_CHARS", "0"))
        ui_preview_cap = int(os.environ.get("EXECUTOR_CONSOLE_UI_MAX_CHARS", "4000"))
        split_ui = os.environ.get("EXECUTOR_CONSOLE_SPLIT_UI", "1").strip().lower() not in (
            "0",
            "false",
            "no",
        )

        print(
            f"# system_prompt={n_sp} 字符 | ui_context={n_ui} 字符 | "
            f"控制台预览 EXECUTOR_PROMPT_PREVIEW_CHARS={preview}"
            + (
                f"（UI map 控制台最多 {ui_preview_cap} 字符；API 仍接收完整文本）"
                if split_ui
                else "（整段截断预览）"
            )
        )

        preview_body = system_prompt
        if split_ui and n_ui:
            if ui_context in system_prompt:
                _ph = "[【控制台】此处为 ui_context 占位；API 仍接收完整 UI 语义地图。]"
                preview_body = system_prompt.replace(ui_context, _ph, 1)
                if ui_preview_cap > 0:
                    print("\n[*] 【UI 语义地图】控制台截断预览：\n")
                    if len(ui_context) > ui_preview_cap:
                        print(ui_context[:ui_preview_cap])
                        print(
                            f"\n... [ui_context 控制台预览截断：前 {ui_preview_cap}/{len(ui_context)} 字符；"
                            "API 仍为完整文本] ..."
                        )
                    else:
                        print(ui_context)
                    print("\n[*] --------- end ui_context preview ---------\n")
                else:
                    print("\n[*] 【UI 语义地图】控制台输出已关闭；API 仍接收完整文本。\n")
            else:
                print(
                    "[!] system_prompt 中未找到 ui_context 原文子串，无法拆分控制台输出；改用整段预览。",
                    file=sys.stderr,
                )
        elif (
            n_ui
            and os.environ.get("EXECUTOR_DUMP_FULL_UI", "").strip().lower() in ("1", "true", "yes")
        ):
            print("\n[*] EXECUTOR_DUMP_FULL_UI=1 — ui_context:\n")
            if ui_preview_cap > 0 and len(ui_context) > ui_preview_cap:
                print(ui_context[:ui_preview_cap])
                print(
                    f"\n... [ui_context 控制台预览截断：前 {ui_preview_cap}/{len(ui_context)} 字符；"
                    "设置 EXECUTOR_CONSOLE_UI_MAX_CHARS 更大可查看更多] ..."
                )
            else:
                print(ui_context)
            print("[*] --------- end ui_context ---------\n")

        if len(preview_body) > preview:
            print(preview_body[:preview])
            print(
                f"\n... [system_prompt 控制台预览截断：前 {preview}/{len(preview_body)} 字符（"
                "若已拆分 ui，长度为替换占位后的预览串）；API 仍为完整原文] ..."
            )
            if tail_preview > 0:
                print(f"\n--- 尾部 {tail_preview} 字符（EXECUTOR_PROMPT_TAIL_PREVIEW_CHARS）---\n")
                print(preview_body[-tail_preview:])
        else:
            print(preview_body)

        # 4. 调用 VLM
        res = self._call_vlm(system_prompt, user_content, screenshot_path=screenshot_path, stage="executor_action")
        print('########################res ######################')
        print(res)
        print('----------------------------------------')

        # 5. 兜底逻辑
        if not res:
            print("[!] VLM 响应为空，返回安全回退动作")
            return {
                "subspace_name": "Error_Recovery",
                "thinking": "VLM 响应失败，执行回退操作",
                "current_page": "未知",
                "target_page": "未知",
                "page_match": False,
                "current_feature": "None",
                "action": "do(action='Back')",
                "finished": False,
                "error_inference": "",
            }
        
        # 6. 验证返回字段完整性
        required_fields = ["thinking", "action", "finished", "error_inference"]
        missing = [f for f in required_fields if f not in res]
        if missing:
            print(f"[!] 响应缺失字段：{missing}，尝试补全")
            res.setdefault("thinking", "未提供详细思考")
            res.setdefault("action", "do(action='Back')")
            res.setdefault("finished", False)
            res.setdefault("subspace_name", "Unknown")
            res.setdefault("current_feature", "None")
            res.setdefault("current_page", "未知")
            res.setdefault("target_page", "未知")
            res.setdefault("page_match", False)
            res.setdefault("error_inference", "")
        
        res = _align_tap_action_with_ui_map(
            res,
            ui_context,
            (res.get("thinking") or "") + "\n" + (sub_task or ""),
        )
        return res

    def scan_subspace_features(self, task: str, screenshot_b64: str) -> List[Dict[str, Any]]:
        """语义扫描工具"""
        prompt = f"分析截图。目标任务是：'{task}'。识别所有功能并按 0-10 优先级排序。返回纯 JSON 数组。"
        try:
            res = self.qwen_client.chat.completions.create(
                model=self.qwen_model,
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{screenshot_b64}"}}
                ]}],
                temperature=0.0,
                **self._completion_kwargs(),
            )
            self.usage_tracker.record(
                stage="executor_feature_scan",
                model=self.qwen_model,
                response=res,
                price=price_for_model(self.qwen_model, self.qwen_cfg.get("pricing_usd_per_m_tokens")),
                meta={"section": self.model_section, "has_screenshot": True},
            )
            content = res.choices[0].message.content
            return sorted(json.loads(re.search(r'\[.*\]', content, re.DOTALL).group(0)), key=lambda x: x.get('priority', 0), reverse=True)
        except Exception:
            return []
        

    def check_if_stuck(self, history_actions: List[str]) -> bool:
        """
        極簡判定：判斷最近幾步動作是否在原地打轉。
        """
        if not history_actions or len(history_actions) < 3:
            return False
            
        # 如果最近三步完全一模一樣，直接判定為 True，甚至不需要問模型
        if len(set(history_actions[-3:])) == 1:
            return True

        # 如果不完全一樣但高度相似，問一下模型
        prompt = f"以下是自動化操作歷史：{history_actions}。這些動作是否在同一個頁面反覆執行相同邏輯且無進展？如果是請回傳 true，否則 false。只回傳一個單詞。"
        try:
            response = self.qwen_client.chat.completions.create(
                model=self.qwen_model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                **self._completion_kwargs(),
            )
            self.usage_tracker.record(
                stage="executor_stuck_check",
                model=self.qwen_model,
                response=response,
                price=price_for_model(self.qwen_model, self.qwen_cfg.get("pricing_usd_per_m_tokens")),
                meta={"section": self.model_section},
            )
            return "true" in response.choices[0].message.content.lower()
        except:
            return False

    _FUSE_CATEGORIES = frozenset(
        {
            "target_not_clickable_or_disabled",
            "wrong_screen_or_need_navigation",
            "blocked_by_dialog_or_permission",
            "blocked_by_initial_setup",
            "need_prerequisite_setting",
            "list_need_scroll",
            "model_repetition_or_wrong_coordinates",
            "unclear_or_other",
        }
    )

    def diagnose_fuse(
        self,
        *,
        fuse_rule_reason: str,
        screenshot_path: str,
        activity: str,
        sub_task: str,
        last_action: Optional[str],
        recent_actions: List[str],
        sub_task_step_count: int,
        same_action_count: int,
        stuck_count: int,
        ui_context: str,
        execution_trail_text: str,
    ) -> Dict[str, Any]:
        """
        熔斷觸發後、重啟應用前：用 VLM 結合當前截圖推斷卡死原因。
        """
        ui_max = int(os.environ.get("FUSE_REFLECT_UI_MAX_CHARS", "6000"))
        ui_blob = (ui_context or "").strip()
        if len(ui_blob) > ui_max:
            ui_blob = "...[截断]...\n" + ui_blob[-ui_max:]

        ra = recent_actions[-12:] if recent_actions else []
        trail_caps = int(os.environ.get("FUSE_REFLECT_TRAIL_MAX_CHARS", "32000"))
        trail_blob = (execution_trail_text or "").strip()
        if len(trail_blob) > trail_caps:
            trail_blob = "...[執行軌迹截斷：僅保留末段]...\n" + trail_blob[-trail_caps:]

        user_text = (
            f"【熔斷規則触發說明（系統判定）】{fuse_rule_reason}\n"
            f"【当前 Activity】{activity or '未知'}\n"
            f"【当前子任务】{sub_task or '無'}\n"
            f"【本段子任务已走步數】sub_task_step_count={sub_task_step_count}\n"
            f"【連續相同 action 計數】same_action_count={same_action_count}\n"
            f"【界面连续未变化帧计数】stuck_count={stuck_count}\n"
            f"【上一步動作】{last_action or '無'}\n"
            f"【最近若干動作序列（末段摘要）】{json.dumps(ra, ensure_ascii=False)}\n\n"
            f"【完整执行轨迹（时间序；含每步 thinking / action / error_inference）】\n{trail_blob}\n\n"
            f"【UI 语义地图节选】\n{ui_blob if ui_blob else '（無）'}\n\n"
            f"請根據截圖、執行軌跡與上文輸出 JSON；fuse_rule 請原樣抄写：{fuse_rule_reason}"
        )

        print("\n" + "=" * 26 + " [🔍 FUSE REFLECT — VLM] " + "=" * 26)
        res = self._call_vlm(
            FUSE_REFLECT_SYSTEM_PROMPT,
            [{"type": "text", "text": user_text}],
            screenshot_path=screenshot_path,
            stage="executor_fuse_reflect",
        )
        if not res:
            out = {
                "fuse_rule": fuse_rule_reason,
                "category": "unclear_or_other",
                "primary_cause": "VLM 診斷調用失敗或返回為空",
                "evidence_from_screenshot": "無",
                "confidence": "low",
                "error_inference_consolidation": "",
                "diagnose_error": True,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            print("=" * 76)
            return out

        cat = (res.get("category") or "").strip()
        if cat not in self._FUSE_CATEGORIES:
            res["category"] = "unclear_or_other"
            res["category_normalized_from"] = cat or "(empty)"

        res.pop("suggested_mitigation", None)
        res.setdefault("fuse_rule", fuse_rule_reason)
        res.setdefault("primary_cause", "")
        res.setdefault("evidence_from_screenshot", "")
        res.setdefault("error_inference_consolidation", "")
        cof = (res.get("confidence") or "low").strip().lower()
        if cof not in ("high", "medium", "low"):
            cof = "low"
        res["confidence"] = cof

        print(json.dumps(res, ensure_ascii=False, indent=2))
        print("=" * 76)
        return res

    def predict_plan(self, main_task: str, app_map_global: str) -> Dict[str, Any]:
        """
        戰略生成：在任務開始前生成全局導航規劃。
        """
        print('\n' + '='*30 + ' [📅 PLANNING PHASE] ' + '='*30)
        system_prompt = PLANNER_SYSTEM_PROMPT.format(
            task=main_task,
            app_map_global=app_map_global
        )
        
        # 這裡調用 VLM 獲取 JSON
        res = self._call_vlm(system_prompt, [{"type": "text", "text": "請生成任務執行規劃"}], stage="executor_planner")
        
        if not res:
            return {"steps": [{"step_id": 1, "goal": "直接執行主線任務", "expected_activity": "MainActivity"}]}
            
        print(f"[*] 全局規劃已生成，共 {len(res.get('steps', []))} 個大步驟")
        return res
