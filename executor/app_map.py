# executor/app_map.py（新文件）
import json
import os

class AppMapLoader:
    def __init__(self, map_path: str):
        self.map_path = map_path
        self.units = []
        self.jump_graph = {}  # 组件 → 可跳转到的组件列表
        self.entry_points = []
        self._load()
    
    def _load(self):
        if not os.path.exists(self.map_path):
            print(f"[!] 应用地图文件不存在：{self.map_path}")
            return
        
        with open(self.map_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        self.units = data.get('units') or data.get('topology') or []
        
        # 构建跳转图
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
    
    def get_unit_info(self, unit_id: str) -> dict:
        """获取指定组件的详细信息"""
        for unit in self.units:
            if unit.get('unit_id') == unit_id:
                return unit
        return {}
    
    def get_jump_targets(self, unit_id: str) -> list:
        """获取从当前组件可以跳转到哪些组件"""
        return self.jump_graph.get(unit_id, [])
    
    def find_element_for_target(self, current_unit: str, target_unit: str) -> dict:
        """查找从当前组件跳转到目标组件需要点击哪个元素"""
        for jump in self.jump_graph.get(current_unit, []):
            if jump['target'] == target_unit:
                return jump
        return {}
    
    def get_all_units(self) -> list:
        """获取所有组件列表"""
        return self.units
    
    def get_entry_points(self) -> list:
        """获取所有入口点"""
        return self.entry_points
    
    def to_prompt_context(self, current_unit: str = None, global_overview: bool = False) -> str:
        """生成提示词可用的地图上下文（完整详细版，参考 print_human_report 格式）"""
        
        if not self.units:
            return "【应用地图】: 未加载任何组件\n"
        
        context = "=" * 60 + "\n"
        context += "📱 AIST 应用组件交互语义与跳转地图\n"
        context += "=" * 60 + "\n\n"
        
        for unit in self.units:
            # 组件头部
            unit_id = unit.get('unit_id')
            unit_type = unit.get('unit_type', 'Activity')
            is_entry = unit.get('is_entry_point', False)
            entry_tag = " 🌟 [APP 入口点]" if is_entry else ""
            
            context += f"【组件】: {unit_id} ({unit_type}){entry_tag}\n"
            
            # XML 布局
            if unit.get('layout'):
                context += f"   XML 布局：{unit.get('layout')}\n"
            
            # 提取跳转目标
            destinations = set()
            elements = unit.get('ui_elements', [])
            for el in elements:
                target = (el.get('interaction') or {}).get('target_unit')
                if target:
                    destinations.add(target)
            
            # 跳转图谱
            if destinations:
                # 过滤掉方法名（包含括号的是方法）
                activity_destinations = [d for d in destinations if '(' not in d]
                if activity_destinations:
                    context += f"   🚩 可跳转至：{' ➔ '.join(sorted(activity_destinations))}\n"
                else:
                    context += f"   📍 终点页 (无出站跳转)\n"
            else:
                context += f"   📍 终点页 (无出站跳转)\n"
            
            # 分类显示元素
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
                    
                    # 符号标记
                    if not logic and not target:
                        symbol = "⚪"
                    elif target:
                        symbol = "🔗"
                    else:
                        symbol = "⚡"
                    
                    el_id = el.get('id', 'unknown')
                    el_text = el.get('text', '')
                    source = el.get('source', '')
                    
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