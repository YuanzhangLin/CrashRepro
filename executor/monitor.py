# executor/monitor.py
import subprocess
import threading
import time
import os
import re
from datetime import datetime
from typing import Optional, Callable, List

class CrashMonitor:
    """
    實時監控 ADB Logcat，捕捉 App 崩潰、ANR 和 Java/Native 異常。
    [優化] 捕獲完整的崩潰堆棧日誌，而不只是單行。
    """
    def __init__(self, device_id: Optional[str] = None, callback: Optional[Callable] = None, 
                 log_dir: str = "crash_logs", target_package: str = None):
        self.device_id = device_id
        self.callback = callback
        # --- [關鍵修復] 必須在這裡賦值，否則運行時會報 AttributeError ---
        self.target_package = target_package 
        # -----------------------------------------------------------
        self.stop_event = threading.Event()
        self.process: Optional[subprocess.Popen] = None
        self.crash_found = False
        self.last_crash_info = ""
        self.crash_stack_trace: List[str] = []
        
        # 僅用於「新崩潰塊」入口；堆棧內部的 Exception 類名不得觸發新塊（否則會清空緩衝，丟失 Process: 行）
        self._crash_block_start_markers = (
            "FATAL EXCEPTION",
            "--------- beginning of crash",
            "beginning of crash",
            "Short Msg: Native crash",
            "ANR in ",
        )
        
        self.log_dir = log_dir
        os.makedirs(self.log_dir, exist_ok=True)

    def _get_adb_cmd(self) -> list:
        base = ["adb"]
        if self.device_id:
            base.extend(["-s", self.device_id])
        return base

    def start(self):
        """啟動監控線程"""
        self.stop_event.clear()
        self.crash_found = False
        self.crash_stack_trace = []
        
        # 清空之前的 logcat。Windows/模拟器上该命令偶尔会卡住；清空失败不应阻断执行。
        try:
            subprocess.run(
                self._get_adb_cmd() + ["logcat", "-c"],
                timeout=8,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            print("[!] adb logcat -c 超时，跳过清空旧日志并继续监控。")
        except Exception as e:
            print(f"[!] adb logcat -c 失败，跳过清空旧日志并继续监控：{e}")
        
        self.monitor_thread = threading.Thread(target=self._run_logcat, daemon=True)
        self.monitor_thread.start()
        print("[*] Crash Monitor 啟動，正在實時監控日誌...")

    def _looks_like_crash_block_start(self, line: str) -> bool:
        return any(marker in line for marker in self._crash_block_start_markers)

    @staticmethod
    def _likely_stack_trace_continuation(line: str) -> bool:
        """仍屬於當前 Java/Native crash 區塊的常見模式。"""
        if not line:
            return False
        s = line
        return (
            "AndroidRuntime" in s
            or "FATAL EXCEPTION" in s
            or "Caused by:" in s
            or "\tat " in s
            or "JNI DETECTED" in s
            or "/libc.so" in s
            or "/libc++.so" in s
            or "--------- beginning of crash" in s
            or "beginning of crash" in s
            or "Process:" in s
            or "PID:" in s
            or "BEGIN_" in s
            or "Suppressed:" in s
            or " ... " in s
            or "Fatal signal" in s
            or "native:" in s
            or s.startswith("#")
            or s.startswith("\t")
        )

    def _finalize_crash_block(self, crash_buffer: List[str]) -> None:
        if len(crash_buffer) < 2:
            crash_buffer.clear()
            return
        snap = crash_buffer.copy()
        crash_buffer.clear()
        self._handle_crash(snap)

    def _run_logcat(self):
        """內部的日誌讀取循環"""
        # [優化] 使用 -v threadtime 格式，包含更多詳情
        cmd = self._get_adb_cmd() + ["logcat", "-v", "threadtime", "*:E"]
        CRASH_MAX_LINES = 100
        CRASH_FLUSH_MIN_LINES = 10
        
        try:
            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="ignore",
                bufsize=1,
            )

            in_crash_stack = False
            crash_buffer: List[str] = []

            for line in iter(self.process.stdout.readline, ""):
                if self.stop_event.is_set():
                    break

                raw = line.rstrip("\n\r")
                line_stripped = raw.strip()

                if in_crash_stack:
                    # 開始另一個獨立的崩潰塊頭（換了一場崩潰）→ 先把上一場交給 _handle_crash
                    if (
                        len(crash_buffer) >= CRASH_FLUSH_MIN_LINES
                        and self._looks_like_crash_block_start(raw)
                        and crash_buffer[-1][:24] != raw[:24]
                    ):
                        self._finalize_crash_block(crash_buffer)
                        in_crash_stack = False
                        print(f"\n[🔥] 檢測到新的崩潰塊頭：{line_stripped[:100]}...")
                        in_crash_stack = True
                        crash_buffer.append(raw)
                        continue

                    crash_buffer.append(raw)

                    flush_now = False
                    if len(crash_buffer) >= CRASH_MAX_LINES:
                        flush_now = True
                    elif len(crash_buffer) >= CRASH_FLUSH_MIN_LINES and not self._likely_stack_trace_continuation(raw):
                        # 脱离堆栈形态的其它 E 级组件日志：认为当前崩溃区块结束（不再用「行首是否为数字」，threadtime 每行都以日期开头）。
                        flush_now = True

                    if flush_now:
                        self._finalize_crash_block(crash_buffer)
                        in_crash_stack = False

                    continue

                if self._looks_like_crash_block_start(raw):
                    print(f"\n[🔥] 檢測到崩潰區塊開頭：{line_stripped[:100]}...")
                    in_crash_stack = True
                    crash_buffer.clear()
                    crash_buffer.append(raw)

            if in_crash_stack and crash_buffer:
                self._finalize_crash_block(crash_buffer)

        except Exception as e:
            print(f"[!] Logcat 監控異常：{e}")
        finally:
            self.stop()

    def _handle_crash(self, crash_lines: List[str]):
        """
        [優化] 基於包名核心關鍵字的模糊匹配，解決 .debug 後綴不對稱問題。
        """
        if not crash_lines:
            return

        if self.crash_found:
            return

        # --- [關鍵修改] 更強韌的相關性檢測邏輯 ---
        if self.target_package:
            full_stack = "\n".join(crash_lines)
            full_stack_lower = full_stack.lower()
            target_pkg_lower = self.target_package.lower()
            pkg_parts = target_pkg_lower.split(".")
            core_keyword = ".".join(pkg_parts[:2]) if len(pkg_parts) >= 2 else target_pkg_lower

            process_procs = [
                p.strip().lower()
                for p in re.findall(r"process:\s*([^\s,]+)", full_stack_lower, flags=re.IGNORECASE)
            ]
            is_relevant = (
                target_pkg_lower in full_stack_lower
                or core_keyword in full_stack_lower
                or target_pkg_lower in process_procs
                or any(proc.startswith(core_keyword + ".") for proc in process_procs)
            )

            if not is_relevant:
                head = crash_lines[0][:120] if crash_lines else ""
                print(
                    f"[CrashMonitor] 忽略与 target_package={self.target_package!r} 无关的堆栈片段（首行: {head!r}）"
                )
                return 
        # ------------------------------------------

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.crash_found = True
        self.last_crash_info = crash_lines[0] if crash_lines else "Unknown"
        self.crash_stack_trace = crash_lines
        
        # 1. 打印完整崩潰日誌到控制台
        print("\n" + "="*80)
        print(f"[🔥 TARGET CRASH] 檢測到目標應用相關崩潰，停止循環。")
        print(f"[🔥 TARGET CRASH] 時間：{timestamp}")
        print(f"[🔥 TARGET CRASH] 完整堆棧日誌:")
        print("-"*80)
        for line in crash_lines:
            print(f"  {line}")
        print("-"*80)
        print("="*80)
        
        # 2. 保存崩潰日誌到文件
        crash_log_path = os.path.join(self.log_dir, f"crash_{timestamp}.log")
        try:
            with open(crash_log_path, 'w', encoding='utf-8') as f:
                f.write(f"Target Package Config: {self.target_package}\n")
                f.write(f"Crash Time: {timestamp}\n")
                f.write("="*80 + "\n")
                f.write("\n".join(crash_lines))
            print(f"[🔥 TARGET CRASH] 崩潰日誌已保存：{crash_log_path}")
        except Exception as e:
            print(f"[!] 保存崩潰日誌失敗：{e}")
        
        # 3. 觸發外部回調（通知 Executor 停止任務）
        if self.callback:
            self.callback("\n".join(crash_lines))

    def stop(self):
        """停止監控"""
        self.stop_event.set()
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except:
                self.process.kill()
        print("[*] Crash Monitor 已停止。")

    def check_status(self) -> bool:
        """返回是否發現過崩潰"""
        return self.crash_found

    def get_crash_log(self) -> str:
        """[新增] 獲取完整的崩潰堆棧日誌"""
        return "\n".join(self.crash_stack_trace) if self.crash_stack_trace else ""

    def export_crash_report(self, output_path: str):
        """[新增] 導出崩潰報告"""
        if not self.crash_stack_trace:
            return
        
        try:
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(f"Crash Found: {self.crash_found}\n")
                f.write(f"First Line: {self.last_crash_info}\n")
                f.write("="*80 + "\n")
                f.write("\n".join(self.crash_stack_trace))
            print(f"[*] 崩潰報告已保存：{output_path}")
        except Exception as e:
            print(f"[!] 導出崩潰報告失敗：{e}")
