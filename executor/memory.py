# executor/memory.py
import json
import os
import time
from typing import List, Dict, Any, Optional

class MemoryController:
    """
    雙層 Fuzz 記憶控制器（極簡版）：
    1. 記錄執行器的每一動作
    2. 維護數據狀態（自然語言描述）供分析器參考
    3. 導出變異賬本供分析器判斷覆蓋率
    4. 圖片只存路徑，不存 Base64
    """
    def __init__(self, screenshot_dir: str = "screenshots"):
        self.navigation_trace = [] 
        self.mutation_ledger = []
        self.mutation_attempts: List[Dict[str, Any]] = []
        
        # [核心] 数据状态（就一个字符串，LLM 自由描述）
        self.data_state = "環境初始，無任何用戶數據。"
        
        # 截圖存儲目錄
        self.screenshot_dir = screenshot_dir
        os.makedirs(self.screenshot_dir, exist_ok=True)

        # 最近一次熔斷時 VLM 診斷（供後續 Analyzer 等擴展使用）
        self.last_fuse_diagnosis: Optional[Dict[str, Any]] = None
        self.last_failure_context: Optional[Dict[str, Any]] = None

    def update_data_state(self, new_state: str):
        """更新数据状态（LLM 自然语言描述）"""
        if new_state:
            self.data_state = new_state

    def set_last_fuse_diagnosis(self, diagnosis: Optional[Dict[str, Any]]) -> None:
        self.last_fuse_diagnosis = diagnosis

    def set_last_failure_context(self, context: Optional[Dict[str, Any]]) -> None:
        self.last_failure_context = context

    def get_last_failure_context(self) -> Optional[Dict[str, Any]]:
        return self.last_failure_context

    def get_last_failure_context_note(self) -> str:
        if not self.last_failure_context:
            return ""
        try:
            return "【最近失败现场 / Last Failure Context】\n" + json.dumps(
                self.last_failure_context, ensure_ascii=False, indent=2
            )
        except (TypeError, ValueError):
            return f"【最近失败现场 / Last Failure Context】\n{self.last_failure_context!r}"

    def get_last_fuse_diagnosis_note(self) -> str:
        if not self.last_fuse_diagnosis:
            return ""
        try:
            return "【上次熔斷診斷】\n" + json.dumps(
                self.last_fuse_diagnosis, ensure_ascii=False, indent=2
            )
        except (TypeError, ValueError):
            return f"【上次熔斷診斷】\n{self.last_fuse_diagnosis!r}"

    def get_data_state_for_llm(self) -> str:
        """生成给 LLM 看的数据状态"""
        return f"【當前數據狀態】：{self.data_state}"

    def record_step(self, subspace: str, activity: str, vlm_res: Dict[str, Any], 
                    img_path: str, is_mutation: bool = False, sub_task: str = None):
        """记录执行步骤"""
        step_record = {
            "subspace": subspace,
            "activity": activity,
            "vlm_res": vlm_res,
            "img_path": img_path,
            "sub_task": sub_task,
            "timestamp": time.time()
        }
        
        if is_mutation:
            self.mutation_ledger.append(step_record)
        else:
            self.navigation_trace.append(step_record)

    @staticmethod
    def mutation_key_from_meta(meta: Optional[Dict[str, Any]]) -> str:
        meta = meta or {}
        mutation_type = str(meta.get("mutation_type") or "").strip()
        factors = meta.get("mutated_factors") or meta.get("mutated_conditions") or []
        if isinstance(factors, str):
            factors = [factors]
        factor_part = "+".join(str(x).strip() for x in factors if str(x).strip())
        selection = meta.get("mutation_selection") or {}
        mutated_value = str(meta.get("mutated_value") or selection.get("mutated_value") or "").strip()
        return "|".join([mutation_type, factor_part, mutated_value])

    def record_mutation_attempt(
        self,
        meta: Optional[Dict[str, Any]],
        *,
        segment_id: Optional[int] = None,
        status: str = "planned",
    ) -> Optional[Dict[str, Any]]:
        """Record a structured mutation attempt for duplicate avoidance."""
        key = self.mutation_key_from_meta(meta)
        if not key.strip("|"):
            return None
        now = time.time()
        for item in self.mutation_attempts:
            if item.get("mutation_key") == key:
                item["status"] = status or item.get("status") or "planned"
                item["last_seen_at"] = now
                if segment_id is not None:
                    item.setdefault("segment_ids", [])
                    if segment_id not in item["segment_ids"]:
                        item["segment_ids"].append(segment_id)
                return item

        meta = meta or {}
        item = {
            "mutation_key": key,
            "status": status,
            "segment_ids": [segment_id] if segment_id is not None else [],
            "mutation_type": meta.get("mutation_type", ""),
            "mutated_factors": meta.get("mutated_factors", []),
            "mutated_value": meta.get("mutated_value", "") or (meta.get("mutation_selection") or {}).get("mutated_value", ""),
            "original_value": meta.get("original_value", "") or (meta.get("mutation_selection") or {}).get("original_value", ""),
            "preserved_factors": meta.get("preserved_factors", []),
            "created_at": now,
            "last_seen_at": now,
        }
        self.mutation_attempts.append(item)
        return item

    def update_mutation_attempt_status(self, key: str, status: str) -> None:
        if not key:
            return
        for item in self.mutation_attempts:
            if item.get("mutation_key") == key:
                item["status"] = status
                item["last_seen_at"] = time.time()
                return

    def get_mutation_attempts_for_llm(self) -> str:
        if not self.mutation_attempts:
            return "【结构化变异尝试账本】：暂无。"
        recent = self.mutation_attempts[-30:]
        return "【结构化变异尝试账本｜禁止重复 mutation_key】\n" + json.dumps(
            recent, ensure_ascii=False, indent=2
        )

    def get_ledger_for_llm(self) -> str:
        """返回变异账本摘要"""
        if not self.mutation_ledger and not self.mutation_attempts:
            return "變異賬本為空。請開始第一輪探索。"
        
        ledger_lines = [self.get_mutation_attempts_for_llm(), "", "【變異執行步驟摘要】:"]
        for i, entry in enumerate(self.mutation_ledger[-10:]):
            res = entry['vlm_res']
            sub_task = res.get('sub_task', '執行主線') 
            action = res.get('action', '無')
            ledger_lines.append(
                f"- [嘗試 {i+1}] 目標：{sub_task} | 動作：{action} | 結果：已完成/已探索"
            )
        return "\n".join(ledger_lines)

    def get_execution_trail_for_fuse_reflect(
        self,
        *,
        step_line_cap: int = 1200,
        max_segments: int = 0,
    ) -> str:
        """
        為熔斷反思提供**本 run 至今已記錄**的全部宏步摘要（時間序），含 thinking / action / error_inference。
        max_segments=0 表示不截斷條數（僅受單行長度 cap）；>0 時只保留最後 N 條。
        """
        all_steps = self.navigation_trace + self.mutation_ledger
        all_steps.sort(key=lambda x: x.get("timestamp", 0))
        if max_segments and len(all_steps) > max_segments:
            all_steps = all_steps[-max_segments:]

        lines: List[str] = []
        for i, h in enumerate(all_steps, 1):
            vr = h.get("vlm_res") or {}
            act = (h.get("activity") or "").strip()
            st = (h.get("sub_task") or "").replace("\n", " ").strip()
            think = str(vr.get("thinking") or "").replace("\n", " ").strip()
            action = str(vr.get("action") or "").strip()
            ei = vr.get("error_inference")
            if ei is None:
                ei_txt = ""
            else:
                ei_txt = str(ei).replace("\n", " ").strip()

            def _cap(s: str) -> str:
                s = (s or "").strip()
                return s if len(s) <= step_line_cap else s[: step_line_cap - 3] + "..."

            blk = (
                f"── 紀錄 {i} ── activity={act or '-'} | sub_task={_cap(st)}\n"
                f"thinking: {_cap(think)}\n"
                f"action: {_cap(action)}\n"
                f"error_inference: { _cap(ei_txt) if ei_txt else '(空)' }\n"
            )
            lines.append(blk)

        if not lines:
            return "（尚無任何已記錄的執行步驟。）"
        return "\n".join(lines)

    def get_subspace_history(self, limit: int = 5) -> List[Dict[str, Any]]:
        """获取历史记录（返回图片路径）"""
        all_steps = self.navigation_trace + self.mutation_ledger
        recent_steps = all_steps[-limit:]
        
        history_data = []
        for i, h in enumerate(recent_steps):
            res = h['vlm_res']
            text_desc = (
                f"歷史 Step {i+1}:\n"
                f"- 執行目標：{res.get('sub_task', '主線導航')}\n"
                f"- 思考：{res.get('thinking', '無')}\n"
                f"- 具體動作：{res.get('action', '無')}"
            )
            history_data.append({
                "text": text_desc,
                "img_path": h['img_path']
            })
        return history_data

    def get_task_summary(self) -> str:
        """返回任务摘要"""
        all_steps = self.navigation_trace + self.mutation_ledger
        if not all_steps: return "Start"
        return " -> ".join([h['subspace'] for h in all_steps[-5:]])

    def export_trace(self, filename: str):
        """导出测试报告"""
        try:
            export_data = {
                "final_data_state": self.data_state,  # ← 改名
                "screenshot_dir": self.screenshot_dir,
                "mutation_attempts": self.mutation_attempts,
                "steps": []
            }
            all_data = self.navigation_trace + self.mutation_ledger
            for h in all_data:
                item = h.copy()
                export_data["steps"].append(item)
                
            with open(filename, 'w', encoding='utf-8') as f:
                json.dump(export_data, f, indent=2, ensure_ascii=False)
            print(f"[*] 測試報告已保存：{filename}")
            print(f"[*] 截圖文件位於：{self.screenshot_dir}/")
        except Exception as e:
            print(f"[!] 導出失敗：{e}")

    def clear(self):
        """清空记忆"""
        self.navigation_trace = []
        self.mutation_ledger = []
        self.mutation_attempts = []
        self.last_failure_context = None
        self.data_state = "環境初始，無任何用戶數據。"
   
    def get_tested_subtasks(self) -> str:
        """获取已测试的子任务列表"""
        all_steps = self.navigation_trace + self.mutation_ledger
        subtasks = set()
        
        for step in all_steps:
            sub_task = step.get('sub_task', '')
            if not sub_task:
                vlm_res = step.get('vlm_res', {})
                if vlm_res:
                    sub_task = vlm_res.get('sub_task', '')
            
            if sub_task:
                subtasks.add(sub_task)
        
        if not subtasks:
            return "暂无已测试子任务"
        
        subtask_list = list(subtasks)[-10:]
        return "\n".join([f"- {t}" for t in subtask_list])
