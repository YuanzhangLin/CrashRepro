#!/usr/bin/env bash
# 抓取当前前台界面的无障碍布局 XML（依赖设备上的 uiautomator）。
# 用法：
#   ./dump_ui_xml.sh [输出文件.xml]
# 多设备：
#   ANDROID_SERIAL=<serial> ./dump_ui_xml.sh
set -euo pipefail

OUT="${1:-ui_dump.xml}"
REMOTE="/sdcard/directed_plan2_ui_dump.xml"

if [[ -n "${ANDROID_SERIAL:-}" ]]; then
  ADB=(adb -s "${ANDROID_SERIAL}")
else
  ADB=(adb)
fi

"${ADB[@]}" shell uiautomator dump "${REMOTE}"
"${ADB[@]}" pull "${REMOTE}" "${OUT}"
echo "[✅] 已保存：${OUT}（远端：${REMOTE}）"
