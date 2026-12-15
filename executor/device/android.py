import base64
import subprocess
import time
import xml.etree.ElementTree as ET
import re
import os
import shlex
from typing import List, Optional, Dict, Any, Tuple

class AndroidDevice:
    """
    Android 設備交互層：支持歸一化座標轉換與 UI 語義精煉。
    """
    def __init__(self, device_id: Optional[str] = None, use_adb_keyboard: bool = True):
        self.device_id = device_id
        self.use_adb_keyboard = use_adb_keyboard
        self.target_package: Optional[str] = None
        # 獲取物理分辨率
        self.width, self.height = self._get_screen_size()
        print(f"[*] 設備連接成功: 物理分辨率 {self.width}x{self.height}")
        if use_adb_keyboard:
            print("[*] ADB Keyboard：預設開啟（含 & / 非 ASCII 走 ADB_INPUT_B64；設備須安裝並啟用該 IME）")

    def _get_adb_prefix(self) -> List[str]:
        return ["adb", "-s", self.device_id] if self.device_id else ["adb"]

    def _run_cmd(self, args: List[str], timeout: int = 15) -> str:
        cmd = self._get_adb_prefix() + args
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="ignore")
            return result.stdout.strip()
        except Exception as e:
            print(f"[!] ADB 指令執行失敗: {e}")
            return ""

    def _get_screen_size(self) -> tuple:
        output = self._run_cmd(["shell", "wm", "size"])
        match = re.search(r'(\d+)x(\d+)', output)
        if match:
            return int(match.group(1)), int(match.group(2))
        return 1080, 2400

    @staticmethod
    def _parse_bool_arg(action_str: str, name: str = "enabled") -> Optional[bool]:
        m = re.search(rf"{name}\s*=\s*(true|false|1|0|yes|no)", action_str, re.I)
        if not m:
            return None
        return m.group(1).lower() in ("true", "1", "yes")

    @staticmethod
    def _parse_string_arg(action_str: str, name: str) -> str:
        m = re.search(rf"{name}\s*=\s*['\"]([^'\"]+)['\"]", action_str)
        return m.group(1).strip() if m else ""

    def set_wifi(self, enabled: bool) -> None:
        state = "enable" if enabled else "disable"
        print(f"[Device] 設置 WiFi: {state}")
        out = self._run_cmd(["shell", "svc", "wifi", state], timeout=10)
        if out:
            print(f"[Device] svc wifi 輸出: {out[:300]}")

    def set_mobile_data(self, enabled: bool) -> None:
        state = "enable" if enabled else "disable"
        print(f"[Device] 設置 Mobile Data: {state}")
        out = self._run_cmd(["shell", "svc", "data", state], timeout=10)
        if out:
            print(f"[Device] svc data 輸出: {out[:300]}")

    def set_airplane_mode(self, enabled: bool) -> None:
        value = "1" if enabled else "0"
        print(f"[Device] 設置 Airplane Mode: {'enable' if enabled else 'disable'}")
        out = self._run_cmd(["shell", "settings", "put", "global", "airplane_mode_on", value], timeout=10)
        if out:
            print(f"[Device] settings airplane_mode_on 輸出: {out[:300]}")
        # Broadcast is required on many devices for the setting change to take effect.
        bcast = self._run_cmd(
            [
                "shell",
                "am",
                "broadcast",
                "-a",
                "android.intent.action.AIRPLANE_MODE",
                "--ez",
                "state",
                "true" if enabled else "false",
            ],
            timeout=10,
        )
        if bcast:
            print(f"[Device] airplane mode broadcast 輸出: {bcast[:300]}")

    def set_offline_mode(self, enabled: bool) -> None:
        """Best-effort network configuration for stable offline/online mutation."""
        print(f"[Device] 設置 Offline Mode: {'enable' if enabled else 'disable'}")
        if enabled:
            # Airplane mode alone does not reliably disable WiFi/mobile data on all devices.
            self.set_wifi(False)
            self.set_mobile_data(False)
            self.set_airplane_mode(True)
        else:
            self.set_airplane_mode(False)
            self.set_wifi(True)
            # Mobile data may fail on emulators or restricted devices; keep it best effort.
            self.set_mobile_data(True)

    def set_location(self, enabled: bool) -> None:
        print(f"[Device] 設置 Location: {'enable' if enabled else 'disable'}")
        # Different Android versions expose different shell entry points. Try the
        # modern command first, then fall back to secure settings.
        modern = "true" if enabled else "false"
        out = self._run_cmd(
            ["shell", "cmd", "location", "set-location-enabled", modern],
            timeout=10,
        )
        if out:
            print(f"[Device] cmd location 輸出: {out[:300]}")
        mode = "3" if enabled else "0"
        fallback = self._run_cmd(["shell", "settings", "put", "secure", "location_mode", mode], timeout=10)
        if fallback:
            print(f"[Device] settings location 輸出: {fallback[:300]}")

    def rotate_screen(self, orientation: str = "") -> None:
        key = (orientation or "").strip().lower()
        mapping = {
            "portrait": "0",
            "0": "0",
            "landscape": "1",
            "1": "1",
            "reverse_portrait": "2",
            "reverse-portrait": "2",
            "2": "2",
            "reverse_landscape": "3",
            "reverse-landscape": "3",
            "3": "3",
        }
        rotation = mapping.get(key)
        if rotation is None:
            raise ValueError(
                "RotateScreen requires orientation='portrait|landscape|reverse_portrait|reverse_landscape'"
            )
        print(f"[Device] 設置屏幕方向: {key} (user_rotation={rotation})")
        self._run_cmd(["shell", "settings", "put", "system", "accelerometer_rotation", "0"], timeout=10)
        out = self._run_cmd(["shell", "settings", "put", "system", "user_rotation", rotation], timeout=10)
        if out:
            print(f"[Device] settings user_rotation 輸出: {out[:300]}")
        time.sleep(1)
        self.width, self.height = self._get_screen_size()
        print(f"[Device] 旋轉後物理分辨率: {self.width}x{self.height}")

    def set_permission(self, permission: str, grant: bool, package: Optional[str] = None) -> None:
        pkg = (package or self.target_package or "").strip()
        perm = (permission or "").strip()
        if not pkg or not perm:
            print("[!] Grant/RevokePermission 需要 target package 和 permission")
            return
        op = "grant" if grant else "revoke"
        print(f"[Device] {op} permission: {pkg} {perm}")
        out = self._run_cmd(["shell", "pm", op, pkg, perm], timeout=10)
        if out:
            print(f"[Device] pm {op} 輸出: {out[:300]}")

    def open_system_settings(self, page: str = "") -> None:
        page_key = (page or "").strip().lower()
        actions = {
            "wifi": "android.settings.WIFI_SETTINGS",
            "network": "android.settings.WIRELESS_SETTINGS",
            "location": "android.settings.LOCATION_SOURCE_SETTINGS",
            "app_details": "android.settings.APPLICATION_DETAILS_SETTINGS",
            "app_permissions": "android.settings.APPLICATION_APPLICATION_INFO_SETTINGS",
            "date": "android.settings.DATE_SETTINGS",
            "language": "android.settings.LOCALE_SETTINGS",
            "settings": "android.settings.SETTINGS",
        }
        action = actions.get(page_key, actions["settings"])
        print(f"[Device] 打開系統設置: page={page_key or 'settings'} action={action}")
        if page_key in ("app_details", "app_permissions") and self.target_package:
            self._run_cmd(
                [
                    "shell",
                    "am",
                    "start",
                    "-a",
                    "android.settings.APPLICATION_DETAILS_SETTINGS",
                    "-d",
                    f"package:{self.target_package}",
                ],
                timeout=10,
            )
            return
        self._run_cmd(["shell", "am", "start", "-a", action], timeout=10)

    def is_package_installed(self, package: str) -> bool:
        """Return True when the package is installed on the current device."""
        if not package:
            return False
        out = self._run_cmd(["shell", "pm", "path", package], timeout=10)
        return bool(out.strip().startswith("package:"))

    def install_apk(self, apk_path: str, *, downgrade: bool = True, reinstall: bool = True) -> bool:
        """Install an APK with adb install. Returns True on success."""
        args = ["install"]
        if reinstall:
            args.append("-r")
        if downgrade:
            args.append("-d")
        args.append(apk_path)
        cmd = self._get_adb_prefix() + args
        print(f"[Device] 安装 APK: {' '.join(cmd)}")
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120,
                encoding="utf-8",
                errors="ignore",
            )
        except Exception as e:
            print(f"[!] APK 安装命令异常: {e}")
            return False
        output = "\n".join(x for x in (result.stdout.strip(), result.stderr.strip()) if x)
        if output:
            print(f"[Device] adb install 输出: {output[:800]}")
        return result.returncode == 0 and "Success" in output

    def _map_to_1000(self, px: int, py: int) -> tuple:
        """物理像素 -> 0-1000"""
        # mx = int((px / self.width) * 1000)
        # my = int((py / self.height) * 1000)
        mx = px
        my = py
        return mx, my

    def _map_from_1000(self, mx: int, my: int) -> tuple:
        """0-1000 -> 物理像素"""
        # px = int((mx / 1000.0) * self.width)
        # py = int((my / 1000.0) * self.height)
        # 邊界保護
        # px = max(0, min(px, self.width - 1))
        # py = max(0, min(py, self.height - 1))
        px = mx
        py = my
        return px, py
    

    def long_press(self, mx: int, my: int, duration: int = 1500):
        """
        💡 新增：長按功能
        透過將 swipe 的起點與終點設為相同來實現。
        """
        px, py = self._map_from_1000(mx, my)
        # px, py = mx, my
        print(f"[Device] 執行物理長按: ({px}, {py}), 耗時: {duration}ms")
        self._run_cmd(["shell", "input", "swipe", str(px), str(py), str(px), str(py), str(duration)])

    def get_screenshot(self, local_path: str):
        self._run_cmd(["shell", "screencap", "-p", "/sdcard/screen.png"])
        return self._run_cmd(["pull", "/sdcard/screen.png", local_path])

    def get_current_activity(self) -> str:
        """獲取當前頁面的 Activity 名稱"""
        output = self._run_cmd(["shell", "dumpsys", "window", "|", "grep", "mCurrentFocus"])
        if "/" in output:
            try:
                return output.split("/")[-1].replace("}", "").strip()
            except:
                return "UnknownActivity"
        return "UnknownActivity"


    # def get_ui_context(self) -> str:
    #     """
    #     解析 XML 並生成精煉的歸一化 UI 列表
    #     [修改] 增加 Drawer 检测，过滤被遮挡的元素
    #     """
    #     # 1. 獲取 UI XML
    #     self._run_cmd(["shell", "uiautomator", "dump", "/sdcard/view.xml"])
    #     xml_data = self._run_cmd(["shell", "cat", "/sdcard/view.xml"])
    #     if not xml_data: 
    #         return "無法獲取 UI Context"

    #     elements = []
    #     drawer_elements = []  # [新增] 存储 Drawer 内的元素
    #     is_drawer_open = False  # [新增] Drawer 状态标记
        
    #     try:
    #         # 2. 清理 XML
    #         xml_data = re.sub(r'[^\x09\x0A\x0D\x20-\x7E]+', '', xml_data)
    #         root = ET.fromstring(xml_data)
            
    #         # [新增] 第一遍遍历：检测 Drawer 状态
    #         for node in root.iter('node'):
    #             resource_id = node.get('resource-id', '').lower()
    #             class_name = node.get('class', '').lower()
                
    #             # 检测 Drawer 容器
    #             if any(k in resource_id or k in class_name for k in ['drawer', 'navigation', 'sliding']):
    #                 # 检查是否有子元素且可见
    #                 child_count = len(list(node))
    #                 is_visible = node.get('visible-to-user') == 'true'
                    
    #                 if child_count > 3 and is_visible:  # 有多个子元素且可见
    #                     is_drawer_open = True
    #                     print(f"[DEBUG] 检测到 Drawer 已打开，子元素数量：{child_count}")
    #                     break
            
    #         # 3. 第二遍遍历：解析元素
    #         for node in root.iter('node'):
    #             # 获取基本信息
    #             text = node.get('text', '').strip()
    #             desc = node.get('content-desc', '').strip()
    #             resource_id = node.get('resource-id', '').strip()
    #             is_clickable = node.get('clickable') == 'true'
    #             is_long_clickable = node.get('long-clickable') == 'true'
    #             is_checkable = node.get('checkable') == 'true'
    
    #             is_scrollable = node.get('scrollable') == 'true'
    #             is_visible = node.get('visible-to-user') == 'true'
                
    #             # 过滤没有 bounds 的节点
    #             bounds_str = node.get('bounds')
    #             if not bounds_str:
    #                 continue
                
    #             # 解析边界
    #             b = list(map(int, re.findall(r'\d+', bounds_str)))
    #             if len(b) != 4:
    #                 continue
                
    #             # 计算元素尺寸
    #             width = b[2] - b[0]
    #             height = b[3] - b[1]
    #             if width < 10 or height < 10:
    #                 continue
                
    #             # 计算归一化中心坐标
    #             cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
    #             mx, my = self._map_to_1000(cx, cy)
                
    #             # [新增] Drawer 逻辑：如果 Drawer 打开，只保留 Drawer 内的元素
    #             if is_drawer_open:
    #                 # 检查当前元素是否在 Drawer 容器内
    #                 parent = node
    #                 in_drawer = False
    #                 while parent is not None and parent != root:
    #                     parent_id = parent.get('resource-id', '').lower()
    #                     parent_class = parent.get('class', '').lower()
    #                     if any(k in parent_id or k in parent_class for k in ['drawer', 'navigation', 'sliding']):
    #                         in_drawer = True
    #                         break
    #                     parent = parent.getparent()
                    
    #                 # 如果不在 Drawer 内，跳过（被遮挡）
    #                 if not in_drawer and not any(k in resource_id.lower() for k in ['drawer', 'navigation']):
    #                     continue
                
    #             # 生成标签
    #             label = text if text else desc
                
    #             if not label and resource_id:
    #                 rid = resource_id.split('/')[-1]
    #                 label = f"[ID] {rid}"
                
    #             if not label:
    #                 if resource_id:
    #                     rid = resource_id.split('/')[-1]
    #                     if any(k in rid.lower() for k in ['btn', 'button', 'fab']):
    #                         label = f"[Button] {rid}"
    #                     elif any(k in rid.lower() for k in ['nav', 'menu', 'tab']):
    #                         label = f"[Nav] {rid}"
    #                     elif any(k in rid.lower() for k in ['list', 'recycler', 'scroll']):
    #                         label = f"[Scroll] {rid}"
    #                     else:
    #                         label = f"[Widget] {rid}"
    #                 elif is_scrollable:
    #                     label = "[Scroll] scrollable_area"
    #                 elif is_long_clickable:
    #                     label = "[LongClick] long_clickable"
    #                 elif is_clickable:
    #                     label = "[Click] clickable_area"
    #                 else:
    #                     label = "[View] ui_element"
                
    #             # 生成详细信息字符串
    #             info_parts = []
    #             if is_clickable:
    #                 info_parts.append("clickable")
    #             if is_long_clickable:
    #                 info_parts.append("long_clickable")
    #             if is_checkable:
    #                 info_parts.append("checkable")
    #             if is_scrollable:
    #                 info_parts.append("scrollable")
                
    #             info_str = ",".join(info_parts) if info_parts else "static"
                
    #             # 输出元素
    #             if resource_id:
    #                 elements.append(f"- {label}: [{info_str}] pos=[{mx},{my}] size=[{width}x{height}] id={resource_id.split('/')[-1]}")
    #             else:
    #                 elements.append(f"- {label}: [{info_str}] pos=[{mx},{my}] size=[{width}x{height}]")
            
    #         # 按坐标排序
    #         elements = sorted(elements, key=lambda x: int(re.search(r'pos=\[(\d+),(\d+)\]', x).group(2)) if re.search(r'pos=\[(\d+),(\d+)\]', x) else 999)
            
    #         # [新增] Drawer 状态提示
    #         if is_drawer_open:
    #             elements.insert(0, f"⚠️ [Drawer 已打开] 只显示 Drawer 内元素，主界面元素已过滤")
            
    #         return "\n".join(elements[:80])
            
    #     except Exception as e:
    #         print(f"[!] UI Context 解析異常：{e}")
    #         return "UI Context 解析異常"


    def get_ui_context(self) -> str:
        # 1. 獲取 UI XML
        self._run_cmd(["shell", "uiautomator", "dump", "/sdcard/view.xml"])
        xml_data = self._run_cmd(["shell", "cat", "/sdcard/view.xml"])
        if not xml_data: 
            return "無法獲取 UI Context"


        try:
            # 清理非法字符并解析
            xml_data = re.sub(r'[^\x09\x0A\x0D\x20-\x7E]+', '', xml_data)
            root = ET.fromstring(xml_data)
            
            # 获取实际屏幕尺寸 (从根节点解析)
            root_node = root if root.tag == 'node' else root.find('.//node')
            root_bounds = root_node.get('bounds', '[0,0][1000,1000]')
            real_res = list(map(int, re.findall(r'\d+', root_bounds)))
            real_w, real_h = real_res[2], real_res[3]

            # 建立父节点映射表 (用于向上追溯)
            parent_map = {c: p for p in root.iter() for c in p}
            
            # --- [步骤 1] 精准识别 Drawer 面板 ---
            drawer_panels = []
            is_drawer_open = False
            
            for node in root.iter('node'):
                rid = node.get('resource-id', '').lower()
                cls = node.get('class', '').lower()
                b_str = node.get('bounds', '')
                b = list(map(int, re.findall(r'\d+', b_str)))
                if len(b) < 4: continue
                
                width_ratio = (b[2] - b[0]) / real_w
                height_ratio = (b[3] - b[1]) / real_h
                
                # 判定条件：
                # 1. 贴左边 (b[0] == 0)
                # 2. 高度占满全屏 (height_ratio > 0.8)
                # 3. 宽度符合抽屉特征 (0.6 < width_ratio < 0.95) -> 排除全屏容器和窄元素
                if b[0] == 0 and height_ratio > 0.8 and 0.6 < width_ratio < 0.95:
                    # 只要有一个节点符合几何特征且有子节点，即认定 Drawer 开启
                    if len(list(node)) > 0:
                        drawer_panels.append(node)
                        is_drawer_open = True
                        print(f"[*] 命中 Drawer 面板: {rid if rid else cls} | 宽度占比: {width_ratio:.2%}")

            # --- [步骤 2] 解析并过滤重叠元素 ---
            elements = []
            for node in root.iter('node'):
                # 基础过滤：不可见、无坐标、尺寸过小
                if node.get('visible-to-user') == 'false': continue
                bounds_str = node.get('bounds')
                if not bounds_str: continue
                
                b = list(map(int, re.findall(r'\d+', bounds_str)))
                if len(b) != 4 or (b[2]-b[0]) < 10 or (b[3]-b[1]) < 10: continue

                # 【遮挡过滤逻辑】
                if is_drawer_open:
                    in_drawer = False
                    curr = node
                    # 向上追溯：判断当前元素是否属于任何一个识别出的 Drawer 面板内部
                    while curr in parent_map:
                        if curr in drawer_panels:
                            in_drawer = True
                            break
                        curr = parent_map[curr]
                    
                    # 如果 Drawer 打开，且元素不在 Drawer 面板内，则视为被重叠遮挡，直接跳过
                    if not in_drawer:
                        continue

                # --- 提取 Label 和坐标 ---
                text = node.get('text', '').strip()
                desc = node.get('content-desc', '').strip()
                resource_id = node.get('resource-id', '').strip()
                is_clickable = node.get('clickable') == 'true'
                
                cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
                mx, my = self._map_to_1000(cx, cy)
                
                label = text if text else desc
                if not label and resource_id:
                    label = f"[ID] {resource_id.split('/')[-1]}"
                if not label:
                    label = "[Clickable]" if is_clickable else "[View]"
                
                info = "clickable" if is_clickable else "static"
                elements.append(f"- {label}: [{info}] pos=[{mx},{my}] size=[{b[2]-b[0]}x{b[3]-b[1]}]")

            # --- 结果汇总 ---
            if is_drawer_open:
                header = f"⚠️ [Drawer Mode] 已屏蔽被遮挡的元素，当前仅显示 Drawer 内容"
            else:
                header = f"🌐 [Normal Mode] 未检测到 Drawer，显示全屏元素"
            # 不在此 print：避免與 executor/agent 控制台拆分打印重複刷屏
            return f"{header}\n" + "\n".join(elements)

        except Exception as e:
            return f"[!] 解析异常: {str(e)}"


    def tap(self, mx: int, my: int):
        px, py = self._map_from_1000(mx, my)
        # px, py = mx, my
        try:
            print(f"[Device] 執行物理點擊: ({px}, {py})")
            self._run_cmd(["shell", "input", "tap", str(px), str(py)])
        except Exception as e:
            print(e)


    def swipe(self, mx1, my1, mx2, my2, duration=400):
        px1, py1 = self._map_from_1000(mx1, my1)
        px2, py2 = self._map_from_1000(mx2, my2)
        print(f"[Device] 執行物理滑動: ({px1}, {py1}) -> ({px2}, {py2})")
        self._run_cmd(["shell", "input", "swipe", str(px1), str(py1), str(px2), str(py2), str(duration)])


    def clear_text(self, count: int = 50):
            """
            清空輸入框：將光標移至末尾，然後發送退格鍵。
            由於 ADB 傳輸延遲，我們採用單條指令循環的方式以提高速度。
            """
            print(f"[Device] 執行文本清空 (Backspace x{count})")
            # 123 = KEYCODE_MOVE_END, 67 = KEYCODE_DEL
            # 我們通過 shell 循環發送 67，這比在 Python 裡寫循環快得多
            cmd = f"input keyevent 123; for i in $(seq 1 {count}); do input keyevent 67; done"
            self._run_cmd(["shell", cmd])

    @staticmethod
    def _needs_adb_keyboard_text(text: str) -> bool:
        """`input text` 無法可靠輸入 `&`（須 Shift+7）等；非 ASCII 亦常失敗。"""
        if "&" in text:
            return True
        return any(ord(c) > 0x7F for c in text)

    def _type_text_adb_keyboard_b64(self, text: str) -> None:
        """需安裝並啟用 ADB Keyboard（com.android.adbkeyboard），與手動 `ADB_INPUT_B64` 一致。"""
        payload = base64.standard_b64encode(text.encode("utf-8")).decode("ascii")
        out = self._run_cmd(
            ["shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", payload]
        )
        if out:
            print(f"[Device] ADB_INPUT_B64 輸出: {out[:300]}")

    def type_text(self, text: str, clear_first: bool = False):
        """輸入文本，支持可選的預先清空。

        `adb shell input text` 在設備端往往經 `sh -c` 解析，**& ; | ` ( )** 等會被當成
        shell 語法導致截斷或空輸入（例如 `&nbsp;` 中的 `&`）。須用 `sh -c` + 整體引用。
        空格仍按 Android 慣例轉成 ``%s``。

        預設 ``use_adb_keyboard=True``：含 **&** 或非 ASCII 時走 **ADB_INPUT_B64**（須安裝 ADB Keyboard）。
        設 ``use_adb_keyboard=False`` 則僅用 `input text`（`&` 等常失敗）。
        """
        if clear_first:
            self.clear_text()

        print(f"[Device] 執行文本輸入: '{text}'")
        if self.use_adb_keyboard and self._needs_adb_keyboard_text(text):
            print("[Device] 透過 ADB Keyboard 輸入 (ADB_INPUT_B64)")
            self._type_text_adb_keyboard_b64(text)
            return

        safe = text.replace(" ", "%s")
        remote_cmd = f"input text {shlex.quote(safe)}"
        # Keep the remote command as one adb-shell argument. Passing
        # ["shell", "sh", "-c", remote_cmd] can be split by adb/sh so that
        # sh receives only "input" as the -c script, silently losing text args.
        err_hint = self._run_cmd(["shell", remote_cmd])
        if err_hint:
            print(f"[Device] input text shell 輸出: {err_hint[:300]}")

    def key_event(self, code: int):
        self._run_cmd(["shell", "input", "keyevent", str(code)])

    @staticmethod
    def _parse_element_xy(action_str: str) -> Optional[Tuple[int, int]]:
        """只解析 `element=[x,y]`，避免把 `text=` 裡的數字當成點擊座標。"""
        m = re.search(r"element=\[(\d+),\s*(\d+)\]", action_str)
        if m:
            return int(m.group(1)), int(m.group(2))
        return None

    def execute(self, action_str: str):
        """解析並執行歸一化指令"""
        nums = list(map(int, re.findall(r'\d+', action_str)))
        print(nums)
        if "SetWifi" in action_str:
            enabled = self._parse_bool_arg(action_str)
            if enabled is None:
                raise ValueError(f"SetWifi requires enabled=true/false: {action_str}")
            self.set_wifi(enabled)

        elif "SetMobileData" in action_str:
            enabled = self._parse_bool_arg(action_str)
            if enabled is None:
                raise ValueError(f"SetMobileData requires enabled=true/false: {action_str}")
            self.set_mobile_data(enabled)

        elif "SetAirplaneMode" in action_str:
            enabled = self._parse_bool_arg(action_str)
            if enabled is None:
                raise ValueError(f"SetAirplaneMode requires enabled=true/false: {action_str}")
            self.set_airplane_mode(enabled)

        elif "SetOfflineMode" in action_str:
            enabled = self._parse_bool_arg(action_str)
            if enabled is None:
                raise ValueError(f"SetOfflineMode requires enabled=true/false: {action_str}")
            self.set_offline_mode(enabled)

        elif "SetLocation" in action_str:
            enabled = self._parse_bool_arg(action_str)
            if enabled is None:
                raise ValueError(f"SetLocation requires enabled=true/false: {action_str}")
            self.set_location(enabled)

        elif "RotateScreen" in action_str:
            orientation = self._parse_string_arg(action_str, "orientation")
            if not orientation:
                orientation = self._parse_string_arg(action_str, "rotation")
            self.rotate_screen(orientation)

        elif "GrantPermission" in action_str:
            permission = self._parse_string_arg(action_str, "permission")
            package = self._parse_string_arg(action_str, "package")
            self.set_permission(permission, grant=True, package=package or None)

        elif "RevokePermission" in action_str:
            permission = self._parse_string_arg(action_str, "permission")
            package = self._parse_string_arg(action_str, "package")
            self.set_permission(permission, grant=False, package=package or None)

        elif "OpenSystemSettings" in action_str:
            page = self._parse_string_arg(action_str, "page")
            self.open_system_settings(page)

        elif "LongPress" in action_str and len(nums) >= 2:
            # 支援 do(action='LongPress', element=[x, y], duration=1500)
            duration = nums[2] if len(nums) >= 3 else 1500
            self.long_press(nums[0], nums[1], duration)

        elif "Clear" in action_str and len(nums) >= 2:
            self.tap(nums[0], nums[1])
            time.sleep(0.5)
            self.clear_text()

        # 2. 替換操作 (AutoGLM 常用)：Tap -> Clear -> Type
        elif "Replace" in action_str:
            text_match = re.search(r"text=['\"](.*?)['\"]", action_str)
            if text_match and len(nums) >= 2:
                self.tap(nums[0], nums[1])
                time.sleep(0.5)
                self.type_text(text_match.group(1), clear_first=True)

        # 3. 普通輸入（須先讓輸入框獲焦，否則 ADB Keyboard / input text 無落點）
        elif "Type" in action_str:
            text_match = re.search(r"text=['\"](.*?)['\"]", action_str)
            if text_match:
                el = self._parse_element_xy(action_str)
                if el:
                    self.tap(el[0], el[1])
                    time.sleep(0.5)
                else:
                    t0 = text_match.group(1)
                    if self.use_adb_keyboard and self._needs_adb_keyboard_text(t0):
                        print(
                            "[!] Type 未帶 element=[x,y]：ADB Keyboard 注入需要輸入框已獲焦，"
                            "請在 action 中加上與地圖 pos 一致的 element"
                        )
                self.type_text(text_match.group(1))

        elif "Tap" in action_str and len(nums) >= 2:
            self.tap(nums[0], nums[1])
        elif "Swipe" in action_str:
            if len(nums) >= 4:
                dur = nums[4] if len(nums) >= 5 else 400
                self.swipe(nums[0], nums[1], nums[2], nums[3], dur)
            elif len(nums) >= 2:
                # Compatible with do(action='Swipe', element=[x,y], ms=400).
                # Interpret the single point as the start of a default upward scroll.
                dur = nums[2] if len(nums) >= 3 else 400
                x1, y1 = nums[0], nums[1]
                delta = max(240, int(self.height * 0.35))
                x2 = x1
                y2 = max(80, y1 - delta)
                print(
                    "[Device] Swipe 缺少終點，已按默認上滑補全: "
                    f"({x1}, {y1}) -> ({x2}, {y2})"
                )
                self.swipe(x1, y1, x2, y2, dur)
            else:
                raise ValueError(f"Malformed Swipe action: {action_str}")
        elif "Type" in action_str:
            text_match = re.search(r"text=['\"](.*?)['\"]", action_str)
            if text_match: self.type_text(text_match.group(1))
        elif "Back" in action_str: self.key_event(4)
        elif "Enter" in action_str: self.key_event(66)


    def _am_start_component(self, package: str, launch_activity: str) -> str:
        """Build `package/class` for `am start -n` (supports `pkg/cls`, FQCN, or `.RelativeClass`)."""
        s = launch_activity.strip()
        if not s:
            return ""
        if "/" in s:
            return s
        if s.startswith("."):
            return f"{package}{s}"
        return f"{package}/{s}"

    def launch_app(self, package: str, launch_activity: Optional[str] = None):
        """
        启动指定包名的应用。
        若提供 ``launch_activity``（或 cases.json 的 ``launch_activity``），优先 ``am start -n``，
        避免多 LAUNCHER（如 LeakCanary）时 monkey 点到错误入口；失败则回退 monkey。
        """
        print(f"[Device] 啟動應用：{package}")
        explicit = (launch_activity or "").strip()
        if explicit:
            comp = self._am_start_component(package, explicit)
            print(f"[Device] 優先明確組件：am start -n {comp}")
            cmd = self._get_adb_prefix() + ["shell", "am", "start", "-n", comp]
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    encoding="utf-8",
                    errors="ignore",
                )
                out = (result.stdout or "").strip() + (result.stderr or "").strip()
                if result.returncode != 0:
                    print(
                        f"[Device] am start 失敗（exit={result.returncode}），回退 monkey。"
                        + (f" 輸出：{out[:500]}" if out else "")
                    )
                else:
                    time.sleep(2)
                    current_activity = self.get_current_activity()
                    if package in current_activity:
                        print(f"[Device] 應用啟動成功：{current_activity}")
                        return True
                    print(f"[Device] am start 已返回成功但當前頂層異常：{current_activity}，繼續後續流程")
                    return True
            except Exception as e:
                print(f"[Device] am start 異常，回退 monkey：{e}")

        self._run_cmd(["shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"])

        time.sleep(2)

        current_activity = self.get_current_activity()
        if package in current_activity:
            print(f"[Device] 應用啟動成功（monkey）：{current_activity}")
            return True
        print(f"[Device] 應用啟動可能失敗，當前：{current_activity}")
        return False
        
    def force_stop(self, package: str):
        """
        [新增] 強制停止指定包名的應用
        """
        print(f"[Device] 強制停止應用：{package}")
        self._run_cmd(["shell", "am", "force-stop", package])

    def suppress_soft_keyboard_hints(self) -> None:
        """
        在检测到实体/宿主键盘时尽量不弹出软输入法，减少对点击坐标与 UI 分析的干扰。
        （焦点在 EditText 时仍可能短暂出现；模拟器请同时打开 Hardware keyboard。）
        """
        self._run_cmd(
            ["shell", "settings", "put", "secure", "show_ime_with_hard_keyboard", "0"],
            timeout=10,
        )
        print("[Device] 已设置 secure show_ime_with_hard_keyboard=0（尽量不弹软键盘）")
