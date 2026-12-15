import random
from typing import List, Dict, Any, Optional
from executor.memory import MemoryController, UIElement

class SubspaceExplorer:
    """
    子空間探索策略：負責在特定頁面狀態下，尋找未探索的交互點。
    """
    def __init__(self, memory: MemoryController):
        self.memory = memory

    def get_next_action(self, activity: str, layout_hash: str, elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """
        根據當前 UI 元素列表，決定下一個 Fuzz 動作。
        """
        unvisited_elements = []
        
        for el in elements:
            # 構造 UIElement 對象用於哈希比對
            ui_el = UIElement(
                resource_id=el.get("resource-id", ""),
                text=el.get("text", ""),
                bounds=tuple(el.get("bounds", [0,0,0,0]))
            )
            
            # 檢查記憶中心，看這個元素在當前佈局下是否點過
            if not self.memory.is_explored(layout_hash, ui_el):
                # 附加原始對象方便後續操作
                el["_ui_element"] = ui_el 
                unvisited_elements.append(el)

        if not unvisited_elements:
            print(f"[*] 子空間 {layout_hash[:8]} 已完全探索，嘗試執行 'Back' 以跳出。")
            return {"action": "Back", "_metadata": "fuzz_escape"}

        # 策略 1：優先點擊帶文字的（通常更有意義）
        # 策略 2：隨機選擇一個未探索點
        target = random.choice(unvisited_elements)
        
        print(f"[+] Fuzz 發現新元素: {target.get('text') or target.get('resource-id')} at {target['center']}")
        
        return {
            "action": "Tap",
            "element": target["center"],
            "_ui_element": target["_ui_element"], # 傳給 Memory 記錄
            "reason": "Subspace exploration"
        }