#!/usr/bin/env bash
# 真机/模拟器 GUI 执行：ADB + Qwen-VL（run_executor.py）
# 用法：在任意目录执行  bash /path/to/executor.sh
# 前置：已生成 outputs/<CASE_ID>.json；secrets 里 qwen-max（执行 VLM）+ llm（可选，用于执行前 Preflight 文本规划）；
#       包名：默认用 outputs 里 process；可在 configs/cases.json 该 case 下设 "package" 覆盖；PY 传 --package 优先级最高。
#       冷启动：可在 cases.json 该 case 下设 "launch_activity"（完整类名或 pkg/cls），优先 am start -n，避免多 LAUNCHER（如 LeakCanary）；不设则仍为 monkey；PY 传 --launch-activity 优先级最高。
#       应用地图：可在 cases.json 该 case 下设 "app_map": "相对仓库根的 map.json"；与 executor.sh 里 APP_MAP / --app-map 作用相同，CLI 优先。
#       默认假设应用用户数据为空，Preflight 会尝试把「造数/权限」写进主线；禁用在 PY 追加 --no-preflight
#       run 开始时会 adb：show_ime_with_hard_keyboard=0，减少软键盘挡屏；需要软键盘时传 --allow-soft-keyboard
#       默认假定已安装并启用 ADB Keyboard（HTML 实体等）；不需要时 PY 追加 --no-adb-keyboard 或设 USE_ADB_KEYBOARD=0

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export LANG=en_US.UTF-8
export PYTHONIOENCODING=utf-8

# ============ 配置（只改这里）============
CASE_ID="activitydiary_285"
SECRETS="configs/secrets.yaml"
DEVICE=""                 # 留空 = adb 默认设备；多设备时填 serial，如 RFCXA0XXX
MAX_STEPS=120
FUZZ_AFTER_MAIN=0         # 1 = 主线完成后进入变异阶段（--fuzz）
FUZZ_ONLY=0               # 1 = 跳过主线，直接变异（--fuzz-only）
APP_MAP=""                # 可选 UI Map JSON 路径，相对仓库根，如 configs/foo_map.json

# USE_UI_SEMANTIC_MAP=0 时追加 --no-ui-semantic-map（默认 1：注入无障碍树，与先前行为一致）
USE_UI_SEMANTIC_MAP=1
# run_executor 默认启用 ADB Keyboard；未装 IME 时设 0 以追加 --no-adb-keyboard
USE_ADB_KEYBOARD=1
PYTHON_BIN="${PYTHON_BIN:-python}"
PY=("$PYTHON_BIN" "$SCRIPT_DIR/run_executor.py" --case "$CASE_ID" --secrets "$SCRIPT_DIR/$SECRETS" --max-steps "$MAX_STEPS")
[[ -n "$DEVICE" ]] && PY+=(--device "$DEVICE")
[[ -n "$APP_MAP" ]] && PY+=(--app-map "$SCRIPT_DIR/$APP_MAP")
[[ "$FUZZ_AFTER_MAIN" == 1 ]] && PY+=(--fuzz)
[[ "$FUZZ_ONLY" == 1 ]] && PY+=(--fuzz-only)
[[ "$USE_UI_SEMANTIC_MAP" == "0" ]] && PY+=(--no-ui-semantic-map)
[[ "$USE_ADB_KEYBOARD" == "0" ]] && PY+=(--no-adb-keyboard)

exec "${PY[@]}" "$@"
